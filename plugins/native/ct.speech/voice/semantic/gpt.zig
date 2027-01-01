//! V5 语义自回归解码。第一次同时送入音素和参考提示，其后每次只处理新增的一行。
//! 每层保留此前计算的键和值，跨台词只复用模型权重。
const std = @import("std");
const ar = @import("archive.zig");
const op = @import("layers.zig");
const sample = @import("sample.zig");
const update = @import("../progress.zig");
const A = std.mem.Allocator;
const F = []f32;
const V = []const f32;

const h = 512;
const layers = 24;
const max_codes = 1499;
const sizes = blk: {
    var all: [6 + 12 * layers + 1]usize = undefined;
    all[0..6].* = .{ h * 1024, h, 732 * h, 1, 1025 * h, 1 };
    for (0..layers) |i| all[6 + 12 * i ..][0..12].* = .{ 3 * h * h, 3 * h, h * h, h, 4 * h * h, 4 * h, 4 * h * h, h, h, h, h, h };
    all[all.len - 1] = 1025 * h;
    break :blk all;
};

pub const Model = struct {
    data: F,
    w: [sizes.len]V = undefined,
    frequency: [h / 2]f32 = undefined,

    pub fn init(a: A, job: *ar.Memory, weights: []const u8) !Model {
        var net = try ar.Archive.open(job, weights, .gpt);
        defer net.close();
        var count: usize = 0;
        for (sizes) |size| count += size;
        var model = Model{ .data = try a.alloc(f32, count) };
        errdefer a.free(model.data);
        var offset: usize = 0;
        for (sizes, 0..) |size, i| {
            const dst = model.data[offset..][0..size];
            ar.widen(try net.half(i, size), dst);
            model.w[i] = dst;
            offset += size;
        }
        for (&model.frequency, 0..) |*f, i| f.* = @exp(@as(f32, @floatFromInt(i * 2)) * @as(f32, -@log(10000.0) / 512.0));
        return model;
    }
    pub fn deinit(self: *Model, a: A) void {
        a.free(self.data);
        self.* = undefined;
    }
    fn embedding(self: *const Model, row: F, id: i64, pos: usize, comptime text: bool) void {
        const i = if (text) 2 else 4;
        const vec = self.w[i][@as(usize, @intCast(id)) * h ..][0..h];
        if (text) op.add(row, vec) else @memcpy(row, vec);
        const alpha = self.w[i + 1][0];
        for (self.frequency, 0..) |f, j| {
            const v = @as(f32, @floatFromInt(pos)) * f;
            row[j * 2] += alpha * @sin(v);
            row[j * 2 + 1] += alpha * @cos(v);
        }
    }
    fn linear(self: *const Model, id: usize, x: V, y: F, width: usize) void {
        op.product(x, self.w[id], y, width);
        op.addBias(y, self.w[id + 1]);
    }

    fn forward(self: *const Model, work: *Work, x: F, text: usize, logits: *[1025]f32) void {
        const n = x.len / h;
        const end = (work.rows + n) * h;
        const q = work.q[0..x.len];
        const mix = work.mix[0..x.len];
        const qkv = work.temp[0 .. 3 * x.len];
        const ffn = work.temp[0 .. 4 * x.len];
        for (0..layers) |i| {
            const base = 6 + i * 12;
            self.linear(base, x, qkv, h);
            const offset = i * work.stride;
            const k = work.keys[offset..][0..end];
            const v = work.values[offset..][0..end];
            for (0..n) |j| {
                const p = (work.rows + j) * h;
                const source = qkv[j * 3 * h ..];
                @memcpy(q[j * h ..][0..h], source[0..h]);
                @memcpy(k[p..][0..h], source[h .. 2 * h]);
                @memcpy(v[p..][0..h], source[2 * h .. 3 * h]);
            }
            op.attend(q, k, v, mix, work.scores, h, 16, text);
            self.linear(base + 2, mix, q, h);
            op.add(x, q);
            op.normalize(x, self.w[base + 8], self.w[base + 9], 1e-5);
            self.linear(base + 4, x, ffn, h);
            for (ffn) |*z| z.* = @max(0, z.*);
            self.linear(base + 6, ffn, q, h * 4);
            op.add(x, q);
            op.normalize(x, self.w[base + 10], self.w[base + 11], 1e-5);
        }
        work.rows += n;
        op.product(x[x.len - h ..], self.w[294], logits, h);
    }

    pub fn generate(self: *const Model, a: A, phones: []const i64, bert: V, prompt: []const i64, params: sample.Parameters, progress: ?update.Progress) ![]const i64 {
        try params.check();
        var scratch = std.heap.ArenaAllocator.init(a);
        defer scratch.deinit();
        const t = scratch.allocator();
        const prefix = phones.len + prompt.len;
        var work = try Work.init(t, prefix);
        const x = try t.alloc(f32, prefix * h);
        self.linear(0, bert, x[0 .. phones.len * h], 1024);
        for (phones, 0..) |id, i| self.embedding(x[i * h ..][0..h], id, i, true);
        for (prompt, 0..) |id, i| self.embedding(x[(phones.len + i) * h ..][0..h], id, i, false);

        var sampler = sample.Sampler.init(params, prompt);
        var result: [max_codes]i64 = undefined;
        var logits: [1025]f32 = undefined;
        for (0..max_codes) |i| {
            if (i % 8 == 0) try update.report(progress, "生成语义编号", i, 0);
            if (i == 0) {
                self.forward(&work, x, phones.len, &logits);
            } else {
                self.embedding(x[0..h], result[i - 1], prompt.len + i - 1, false);
                self.forward(&work, x[0..h], 0, &logits);
            }
            result[i] = try sampler.draw(&logits, i) orelse {
                try update.report(progress, "生成语义编号", i, i);
                return a.dupe(i64, result[0..i]);
            };
        }
        return error.LineTooLong;
    }
};

const Work = struct {
    keys: F,
    values: F,
    q: F,
    mix: F,
    scores: F,
    temp: F,
    stride: usize,
    rows: usize = 0,

    fn init(a: A, prefix: usize) !Work {
        const capacity = prefix + max_codes;
        const stride = capacity * h;
        return .{
            .keys = try a.alloc(f32, layers * stride),
            .values = try a.alloc(f32, layers * stride),
            .q = try a.alloc(f32, prefix * h),
            .mix = try a.alloc(f32, prefix * h),
            .scores = try a.alloc(f32, @max(prefix * prefix, capacity)),
            .temp = try a.alloc(f32, 4 * prefix * h),
            .stride = stride,
        };
    }
};
