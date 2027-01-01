//! A Cutrans GSV5 adapter stores scale-one F32 low-rank pairs for the
//! attention layers of the GPT and both variants of the acoustic model.
//! The base archives stay read-only. Apply each delta exactly once, to the
//! private F32 weights of the engine selected for this combination.
const std = @import("std");
const gemm = @import("acoustic/math.zig").gemm;
const Memory = @import("cutrans").Memory;
const V = std.json.Value;
const bad = error.InvalidVoiceAdapter;

extern "c" fn open([*:0]const u8, c_int, ...) c_int;
extern "c" fn close(c_int) c_int;
extern "c" fn lseek(c_int, i64, c_int) i64;
extern "c" fn mmap(?*anyopaque, usize, c_int, c_int, c_int, i64) [*]const u8;
extern "c" fn munmap([*]const u8, usize) c_int;

fn item(v: V, key: []const u8) !V {
    if (v != .object) return bad;
    return v.object.get(key) orelse bad;
}
fn text(v: V, key: []const u8) ![]const u8 {
    const value = try item(v, key);
    return if (value == .string) value.string else bad;
}
fn numbers(v: V, key: []const u8) ![2]usize {
    const value = try item(v, key);
    if (value != .array or value.array.items.len != 2) return bad;
    var out: [2]usize = undefined;
    for (value.array.items, &out) |n, *dest| {
        if (n != .integer or n.integer < 0 or n.integer > 96 << 20) return bad;
        dest.* = @intCast(n.integer);
    }
    return out;
}
const Pair = struct {
    a: []const f32,
    b: []const f32,
    columns: usize,
    rows: usize,
    rank: usize,

    fn merge(p: Pair, dst: []const f32) !void {
        if (dst.len != p.columns * p.rows) return bad;
        // These F32 storage arrays have just been expanded from their
        // immutable archives. They have not yet been published for inference.
        gemm(p.rows, p.columns, p.rank, p.b, p.rank, p.a, p.columns, false, @constCast(dst), p.columns, 1, 1);
    }
};
pub const Adapter = struct {
    mapping: Memory.Ticket,
    bytes: []const u8,
    gpt: [24][2]Pair = undefined,
    turbo: [22][4]Pair = undefined,
    dev: [22][4]Pair = undefined,

    pub fn load(memory: *Memory, path: [*:0]const u8) !*Adapter {
        const heap = memory.allocator();
        const fd = open(path, 0);
        if (fd < 0) return bad;
        defer _ = close(fd);
        const length = lseek(fd, 0, 2);
        if (length < 16 or length > 96 << 20) return bad;
        const size: usize = @intCast(length);
        const mapping = memory.account(size, .known) orelse return error.OutOfMemory;
        errdefer mapping.release();
        const bytes = mmap(null, size, 1, 2, fd, 0);
        if (@intFromPtr(bytes) == std.math.maxInt(usize)) return bad;
        errdefer _ = munmap(bytes, size);
        const adapter = try heap.create(Adapter);
        errdefer heap.destroy(adapter);
        adapter.* = .{ .mapping = mapping, .bytes = bytes[0..size] };
        try adapter.parse();
        return adapter;
    }
    pub fn unload(self: *Adapter) void {
        _ = munmap(self.bytes.ptr, self.bytes.len);
        self.mapping.release();
        self.mapping.memory.allocator().destroy(self);
    }
    fn tensor(root: V, payload: []const u8, name: []const u8, rows: usize, cols: usize, ranges: *[448][2]usize, used: *usize) ![]const f32 {
        const v = try item(root, name);
        if (!std.mem.eql(u8, try text(v, "dtype"), "F32")) return bad;
        const shape = try numbers(v, "shape");
        if (shape[0] != rows or shape[1] != cols) return bad;
        const ends = try numbers(v, "data_offsets");
        if (ends[1] > payload.len or ends[0] % 4 != 0 or ends[1] != ends[0] + 4 * rows * cols) return bad;
        ranges[used.*] = ends;
        used.* += 1;
        return @alignCast(std.mem.bytesAsSlice(f32, payload[ends[0]..ends[1]]));
    }
    fn parse(self: *Adapter) !void {
        const header = std.mem.readInt(u64, self.bytes[0..8], .little);
        if (header > 1024 * 1024 or header % 8 != 0 or header > self.bytes.len - 8) return bad;
        var arena = std.heap.ArenaAllocator.init(self.mapping.memory.allocator());
        defer arena.deinit();
        const root = try std.json.parseFromSliceLeaky(V, arena.allocator(), self.bytes[8 .. 8 + header], .{});
        const meta = try item(root, "__metadata__");
        if (root.object.count() != 449 or !std.mem.eql(u8, try text(meta, "format"), "cutrans.gsv5.lora/1")) return bad;
        const rank = try std.fmt.parseInt(usize, try text(meta, "rank"), 10);
        if (rank != 4 and rank != 8 and rank != 16 and rank != 32) return bad;
        const payload = self.bytes[8 + header ..];
        var ranges: [448][2]usize = undefined;
        var used: usize = 0;
        inline for (.{ "gpt", "turbo", "dev" }) |part| {
            const is_gpt = comptime std.mem.eql(u8, part, "gpt");
            const names = if (is_gpt) [_][]const u8{ "qkv", "out" } else [_][]const u8{ "q", "k", "v", "out" };
            for (&@field(self, part), 0..) |*layer, i| {
                for (layer, names, 0..) |*p, projection, k| {
                    const n: usize = if (is_gpt) 512 else 1024;
                    const m: usize = if (is_gpt and k == 0) 1536 else n;
                    var buf: [64]u8 = undefined;
                    const key = try std.fmt.bufPrint(&buf, "{s}.{d}.{s}.a", .{ part, i, projection });
                    const a = try tensor(root, payload, key, rank, n, &ranges, &used);
                    key[key.len - 1] = 'b';
                    p.* = .{ .a = a, .b = try tensor(root, payload, key, m, rank, &ranges, &used), .columns = n, .rows = m, .rank = rank };
                }
            }
        }
        std.mem.sort([2]usize, &ranges, {}, struct {
            fn less(_: void, a: [2]usize, b: [2]usize) bool {
                return a[0] < b[0];
            }
        }.less);
        var offset: usize = 0;
        for (ranges) |r| {
            if (r[0] != offset) return bad;
            offset = r[1];
        }
        if (offset != payload.len) return bad;
        for (std.mem.bytesAsSlice(f32, payload)) |v| if (!(v > -8 and v < 8)) return bad;
    }
    pub fn applySemantic(self: *const Adapter, model: anytype) !void {
        for (self.gpt, 0..) |layer, i| for (layer, 0..) |p, k| try p.merge(model.w[6 + 12 * i + 2 * k]);
    }
    pub fn applyAcoustic(self: *const Adapter, model: anytype) !void {
        const table = if (model.kind == .dev) &self.dev else &self.turbo;
        for (table, 0..) |layer, i| for (layer, 0..) |p, k| try p.merge(model.fields[371 + 14 * i + 2 * k]);
    }
};
