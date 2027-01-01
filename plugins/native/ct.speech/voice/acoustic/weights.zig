//! Storage numbers follow the exact S2 archives authenticated in archive.zig.
//! Both V5 variants share a tensor layout. Keep only the active variant and
//! discard the mapped file once all data needed for inference has been read.
const std = @import("std");
const archive = @import("../semantic/archive.zig");
const m = @import("math.zig");
const A = std.mem.Allocator;
const V = []const f32;
pub const Model = archive.Model;

pub const Bank = struct {
    arena: std.heap.ArenaAllocator,
    kind: Model,
    fields: [681]V = @splat(&.{}),

    pub fn init(allocator: A, job: *archive.Memory, weights: []const u8, kind: Model) !Bank {
        if (kind != .turbo and kind != .dev) return error.InvalidField;
        var file = try archive.Archive.open(job, weights, kind);
        defer file.close();
        var self = Bank{ .arena = std.heap.ArenaAllocator.init(allocator), .kind = kind };
        errdefer self.deinit();
        const a = self.arena.allocator();
        for (0..681) |id| {
            switch (id) {
                // unused prior statistics, input quantizer, training heads
                233...234, 253...256, 258, 316, 317 => continue,
                263...313 => {
                    if ((id - 263) % 3 == 0) try self.normalizedConv(allocator, &file, id);
                    continue;
                },
                677, 678 => continue,
                369...676 => if ((id - 369) % 14 <= 1) continue,
                else => {},
            }
            const v = try read(&file, allocator, id);
            const shape = kernelShape(id);
            if (shape) |s| {
                defer allocator.free(v);
                self.fields[id] = try m.packKernel(a, v, s.channels, s.k);
            } else self.fields[id] = v;
        }
        try self.timeTables(allocator, &file);
        return self;
    }

    fn read(file: *const archive.Archive, a: A, id: usize) ![]f32 {
        return file.read(a, id, file.records[id].len / 2);
    }
    fn kernelShape(id: usize) ?struct { channels: usize, k: usize } {
        for ([_]usize{ 38, 128, 215 }, [_]usize{ 3, 6, 3 }) |start, count| {
            if (id >= start and id < start + 4 * count and (id - start) % 2 == 0)
                return .{ .channels = if ((id - start) % 4 == 0) 192 else 768, .k = 3 };
        }
        return switch (id) {
            239, 241 => .{ .channels = 128, .k = 5 },
            364, 366 => .{ .channels = 64, .k = 31 },
            else => null,
        };
    }

    // WaveNet stores bias, weight_g and weight_v, in that order. Fold g/v
    // once. For each output channel normalize all its input taps together.
    fn normalizedConv(self: *Bank, scratch: A, file: *const archive.Archive, id: usize) !void {
        const a = self.arena.allocator();
        const bias = try read(file, a, id);
        const gain = try read(file, scratch, id + 1);
        defer scratch.free(gain);
        const v = try read(file, scratch, id + 2);
        defer scratch.free(v);
        const k: usize = if (id < 287) 5 else 1;
        if (v.len != gain.len * 512 * k or gain.len != bias.len) return error.BadSpeechTensor;
        for (gain, 0..) |g, i| {
            const row = v[i * 512 * k ..][0 .. 512 * k];
            var total: f64 = 0;
            for (row) |x| total += @as(f64, x) * x;
            const scale = g / @as(f32, @floatCast(@sqrt(total)));
            for (row) |*x| x.* *= scale;
        }
        self.fields[id] = try m.packKernel(a, v, 512, k);
        self.fields[id + 1] = bias;
    }

    /// The accepted samplers all use subsets of t = 0/32 ... 31/32.
    /// Project those times once. This replaces 22x(6144 x 1024) matrix
    /// weights with small tables, while allowing arbitrary supported steps.
    fn timeTables(self: *Bank, scratch: A, file: *const archive.Archive) !void {
        var input: [32 * 256]f32 = undefined;
        const step: f32 = -@log(10000.0) / 127.0;
        for (0..32) |j| {
            for (0..128) |i| {
                const phase = (m.fl(j) * 1000 / 32) * @exp(step * m.fl(i));
                input[j * 256 + i] = @sin(phase);
                input[j * 256 + 128 + i] = @cos(phase);
            }
        }
        const hidden = try scratch.alloc(f32, 32 * 1024);
        defer scratch.free(hidden);
        const emb = try scratch.alloc(f32, 32 * 1024);
        defer scratch.free(emb);
        self.project(318, &input, hidden);
        for (hidden) |*v| v.* = v.* / (1 + @exp(-v.*));
        self.project(320, hidden, emb);
        for (emb) |*v| v.* = v.* / (1 + @exp(-v.*));
        for (0..23) |i| {
            const id = 369 + i * 14;
            const w = try read(file, scratch, id);
            defer scratch.free(w);
            const b = try read(file, scratch, id + 1);
            defer scratch.free(b);
            const lut = try self.arena.allocator().alloc(f32, 32 * b.len);
            m.dense(emb, w, b, lut);
            self.fields[id] = lut;
        }
    }
    pub fn deinit(self: *Bank) void {
        const a = self.arena.child_allocator;
        for (self.fields, 0..) |v, id| {
            if (v.len == 0 or kernelShape(id) != null or (id >= 263 and id <= 313) or (id >= 369 and id <= 677 and (id - 369) % 14 == 0)) continue;
            a.free(v);
        }
        self.arena.deinit();
        self.* = undefined;
    }
    pub fn at(self: *const Bank, id: usize) V {
        return self.fields[id];
    }
    pub fn project(self: *const Bank, id: usize, x: V, y: []f32) void {
        m.dense(x, self.at(id), self.at(id + 1), y);
    }
    pub fn layer(self: *const Bank, a: A, id: usize, x: V) ![]f32 {
        const width = self.at(id + 1).len;
        const y = try a.alloc(f32, x.len / (self.at(id).len / width) * width);
        self.project(id, x, y);
        return y;
    }
    pub fn conv(self: *const Bank, a: A, id: usize, x: V, y: []f32, k: usize) !void {
        return m.conv(a, x, self.at(id), self.at(id + 1), y, k, 1, 1);
    }
};
