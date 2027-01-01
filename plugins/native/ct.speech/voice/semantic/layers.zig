//! 三套网络的共同算子。激活一律按 [时间, 通道] 排列，权重按 [输出, 输入]。
//! 只在执行到当前层时将 HuBERT 和 BERT 的半精度权重展开到工作区。
const std = @import("std");
const A = std.mem.Allocator;
const Archive = @import("archive.zig").Archive;
const F = []f32;
const V = []const f32;
extern fn cblas_sgemm(c_int, c_int, c_int, c_int, c_int, c_int, f32, [*]const f32, c_int, [*]const f32, c_int, f32, [*]f32, c_int) void;
extern fn cblas_sgemv(c_int, c_int, c_int, c_int, f32, [*]const f32, c_int, [*]const f32, c_int, f32, [*]f32, c_int) void;
extern fn vvexpf([*]f32, [*]const f32, *const c_int) void;
extern fn erff(f32) f32;
fn d(n: usize) c_int {
    return @intCast(n);
}

pub fn product(x: V, w: V, out: F, k: usize) void {
    const m = x.len / k;
    const n = w.len / k;
    std.debug.assert(x.len == m * k and w.len == n * k and out.len == m * n);
    if (m == 1) {
        cblas_sgemv(101, 111, d(n), d(k), 1, w.ptr, d(k), x.ptr, 1, 0, out.ptr, 1);
    } else {
        cblas_sgemm(101, 111, 112, d(m), d(n), d(k), 1, x.ptr, d(k), w.ptr, d(k), 0, out.ptr, d(n));
    }
}
pub fn addBias(x: F, b: V) void {
    var i: usize = 0;
    while (i < x.len) : (i += b.len) for (x[i..][0..b.len], b) |*v, y| {
        v.* += y;
    };
}
pub fn add(x: F, y: V) void {
    for (x, y) |*v, t| v.* += t;
}
pub fn normalize(x: F, gamma: V, beta: V, eps: f32) void {
    const n = gamma.len;
    const nf: f32 = @floatFromInt(n);
    var i: usize = 0;
    while (i < x.len) : (i += n) {
        const row = x[i..][0..n];
        var sum: f64 = 0;
        for (row) |v| sum += v;
        const avg: f32 = @floatCast(sum / nf);
        sum = 0;
        for (row) |v| sum += (v - avg) * (v - avg);
        const inv = 1 / @sqrt(@as(f32, @floatCast(sum / nf)) + eps);
        for (row, gamma, beta) |*v, g, b| v.* = (v.* - avg) * inv * g + b;
    }
}
pub fn gelu(x: F) void {
    for (x) |*v| v.* = v.* * 0.5 * (1 + erff(v.* * 0.7071067811865476));
}
fn softmax(x: F, visible: usize) void {
    const row = x[0..visible];
    var hi = row[0];
    for (row[1..]) |v| hi = @max(hi, v);
    for (row) |*v| v.* -= hi;
    vvexpf(row.ptr, row.ptr, &d(visible));
    var sum: f32 = 0;
    for (row) |v| sum += v;
    for (row) |*v| v.* /= sum;
    @memset(x[visible..], 0);
}
/// GPT 的文本前缀双向可见，后面的语义只见此前和当前。
// 生成单步及两套编码器均可见全部给定键值。
pub fn attend(q: V, k: V, v: V, out: F, scratch: F, width: usize, heads: usize, text: usize) void {
    const m = q.len / width;
    const n = k.len / width;
    const span = width / heads;
    const scale = 1 / @sqrt(@as(f32, @floatFromInt(span)));
    std.debug.assert(k.len == v.len and q.len == out.len and m * n <= scratch.len and text <= n);
    for (0..heads) |head| {
        const start = head * span;
        cblas_sgemm(101, 111, 112, d(m), d(n), d(span), scale, q.ptr + start, d(width), k.ptr + start, d(width), 0, scratch.ptr, d(n));
        for (0..m) |i| softmax(scratch[i * n ..][0..n], if (text == 0) n else @max(text, i + 1));
        cblas_sgemm(101, 111, 111, d(m), d(span), d(n), 1, scratch.ptr, d(n), v.ptr + start, d(width), 0, out.ptr + start, d(width));
    }
}
const Writer = struct {
    net: *const Archive,
    scratch: F,
    fn weight(w: Writer, offset: usize, id: usize, len: usize) !V {
        const target = w.scratch[offset..][0..len];
        @import("archive.zig").widen(try w.net.half(id, len), target);
        return target;
    }
    fn linear(w: Writer, id: usize, x: V, y: F, k: usize, n: usize) !void {
        product(x, try w.weight(0, id, k * n), y, k);
        addBias(y, try w.weight(0, id + 1, n));
    }
    fn norm(w: Writer, id: usize, x: F, n: usize, eps: f32) !void {
        const g = try w.weight(0, id, n);
        const b = try w.weight(n, id + 1, n);
        normalize(x, g, b, eps);
    }
};

pub fn encode(scratch: A, net: *const Archive, x: F, comptime bert: bool) !void {
    const h = if (bert) 1024 else 768;
    const n = x.len / h;
    const eps = if (bert) 1e-12 else 1e-5;
    const first = if (bert) 6 else 19;
    var work = std.heap.ArenaAllocator.init(scratch);
    defer work.deinit();
    const a = work.allocator();
    const w = Writer{ .net = net, .scratch = try a.alloc(f32, 4 * h * h) };
    const q = try a.alloc(f32, x.len);
    const k = try a.alloc(f32, x.len);
    const v = try a.alloc(f32, x.len);
    const mix = try a.alloc(f32, x.len);
    const hidden = try a.alloc(f32, 4 * x.len);
    const scores = try a.alloc(f32, n * n);
    // 24 层 BERT 的 hidden_states[-3] 是第 22 层输出。HuBERT 需要全部 12 层。
    for (0..if (bert) 22 else 12) |i| {
        const p = first + 16 * i;
        try w.linear(p + if (bert) 0 else 4, x, q, h, h);
        try w.linear(p + if (bert) 2 else 0, x, k, h, h);
        try w.linear(p + if (bert) 4 else 2, x, v, h, h);
        attend(q, k, v, mix, scores, h, h / 64, 0);
        try w.linear(p + 6, mix, q, h, h);
        add(x, q);
        try w.norm(p + 8, x, h, eps);
        try w.linear(p + 10, x, hidden, h, 4 * h);
        gelu(hidden);
        try w.linear(p + 12, hidden, q, 4 * h, h);
        add(x, q);
        try w.norm(p + 14, x, h, eps);
    }
}
pub fn bertChars(a: A, net: *const Archive, tokens: []const i64) !F {
    if (tokens.len < 3 or tokens.len > 512) return error.InvalidText;
    const embeddings = try net.half(1, 21128 * 1024);
    const position = try net.half(2, 512 * 1024);
    const kind = try net.half(3, 2 * 1024);
    const result = try a.alloc(f32, tokens.len * 1024);
    errdefer a.free(result);
    for (tokens, 0..) |token, i| {
        if (token < 0 or token >= 21128) return error.InvalidText;
        const offset = @as(usize, @intCast(token)) * 1024;
        for (result[i * 1024 ..][0..1024], 0..) |*dst, j| dst.* = @as(f32, embeddings[offset + j]) + @as(f32, kind[j]) + @as(f32, position[i * 1024 + j]);
    }
    var scratch: [2048]f32 = undefined;
    const w = Writer{ .net = net, .scratch = &scratch };
    try w.norm(4, result, 1024, 1e-12);
    try encode(a, net, result, true);
    return result;
}
