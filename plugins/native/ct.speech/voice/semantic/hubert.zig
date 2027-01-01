//! HuBERT 对参考声的短时特征编码。V5 使用步长 2 的卷积把帧率降到 25 Hz，
//! 再对每帧查找最近的码本向量，得到 GPT 起始提示和声学段共用的编号。
const std = @import("std");
const audio = @import("audio.zig");
const ar = @import("archive.zig");
const layers = @import("layers.zig");
const A = std.mem.Allocator;
const F = []f32;
const V = []const f32;
const Archive = ar.Archive;

// [输出通道, 输入通道, 采样位置] 转成可直接乘时间窗口的连续矩阵。
fn convWeights(a: A, net: *const Archive, id: usize, out: usize, in: usize, size: usize) !F {
    const src = try net.half(id, out * in * size);
    const w = try a.alloc(f32, src.len);
    for (0..out) |o| {
        const p = o * in * size;
        for (0..in) |i| for (0..size) |j| {
            w[p + j * in + i] = src[p + i * size + j];
        };
    }
    return w;
}

fn groupNorm(net: *const Archive, x: F) !void {
    const gamma = try net.half(2, 512);
    const beta = try net.half(3, 512);
    const count: f64 = @floatFromInt(x.len / 512);
    var sum: [512]f64 = @splat(0);
    var square: [512]f64 = @splat(0);
    var scale: [512]f32 = undefined;
    var mean: [512]f32 = undefined;
    for (x, 0..) |v, i| {
        sum[i % 512] += v;
        square[i % 512] += @as(f64, v) * v;
    }
    for (0..512) |i| {
        const m = sum[i] / count;
        const variance = square[i] / count - m * m;
        mean[i] = @floatCast(m);
        scale[i] = @as(f32, gamma[i]) / @sqrt(@as(f32, @floatCast(variance)) + 1e-5);
    }
    for (x, 0..) |*v, i| {
        const j = i % 512;
        v.* = (v.* - mean[j]) * scale[j] + @as(f32, beta[j]);
    }
}

fn conv(page: A, net: *const Archive, x: V, id: usize, size: usize) !F {
    const stride: usize = if (id == 1) 5 else 2;
    const channels: usize = if (id == 1) 1 else 512;
    const frames = (x.len / channels - size) / stride + 1;
    const w = try convWeights(page, net, id, 512, channels, size);
    defer page.free(w);
    const k = size * channels;
    const y = try page.alloc(f32, frames * 512);
    errdefer page.free(y);
    // 分块取相邻窗口，避免将十秒的原音再扩成完整的卷积输入。
    const chunk = 256;
    const block = try page.alloc(f32, chunk * k);
    defer page.free(block);
    var start: usize = 0;
    while (start < frames) : (start += chunk) {
        const n: usize = @min(chunk, frames - start);
        for (0..n) |i| @memcpy(block[i * k ..][0..k], x[(start + i) * stride * channels ..][0..k]);
        layers.product(block[0 .. n * k], w, y[start * 512 ..][0 .. n * 512], k);
    }
    if (id == 1) try groupNorm(net, y);
    layers.gelu(y);
    return y;
}

// 16 组位置卷积，每组 48 通道。weight_norm 沿核的 128 个采样点分别归一化。
fn position(page: A, net: *const Archive, x: F) !void {
    var work = std.heap.ArenaAllocator.init(page);
    defer work.deinit();
    const a = work.allocator();
    const g = try net.half(15, 128);
    const v = try net.half(16, 768 * 48 * 128);
    var norms: [128]f64 = @splat(0);
    for (v, 0..) |z, i| norms[i % 128] += @as(f64, z) * z;
    var scale: [128]f32 = undefined;
    for (&scale, norms, g) |*s, n, b| s.* = @floatCast(b / @sqrt(n));
    const k = 128 * 48;
    const frames = x.len / 768;
    const w = try a.alloc(f32, 48 * k);
    const padded = try a.alloc(f32, (frames + 128) * 48);
    @memset(padded, 0);
    const block = try a.alloc(f32, frames * k);
    const tmp = try a.alloc(f32, frames * 48);
    const y = try a.alloc(f32, x.len);
    for (0..16) |group| {
        const start = group * 48;
        for (0..48) |o| {
            for (0..48) |c| {
                const offset = ((start + o) * 48 + c) * 128;
                for (0..128) |j| w[o * k + j * 48 + c] = @as(f32, v[offset + j]) * scale[j];
            }
        }
        for (0..frames) |i| @memcpy(padded[(i + 64) * 48 ..][0..48], x[i * 768 + start ..][0..48]);
        for (0..frames) |i| @memcpy(block[i * k ..][0..k], padded[i * 48 ..][0..k]);
        layers.product(block, w, tmp, k);
        for (0..frames) |i| @memcpy(y[i * 768 + start ..][0..48], tmp[i * 48 ..][0..48]);
    }
    layers.addBias(y, try net.read(a, 14, 768));
    layers.gelu(y);
    layers.add(x, y);
    layers.normalize(x, try net.read(a, 17, 768), try net.read(a, 18, 768), 1e-5);
}

pub fn encode(a: A, net: *const Archive, pcm: V) !F {
    const page = a;
    var x = try audio.resample(page, pcm, 1, 9600);
    defer page.free(x);
    for ([_]usize{ 1, 4, 5, 6, 7, 8, 9 }, [_]usize{ 10, 3, 3, 3, 3, 2, 2 }) |id, k| {
        const next = try conv(page, net, x, id, k);
        page.free(x);
        x = next;
    }
    var work = std.heap.ArenaAllocator.init(page);
    defer work.deinit();
    const t = work.allocator();
    layers.normalize(x, try net.read(t, 10, 512), try net.read(t, 11, 512), 1e-5);
    const y = try a.alloc(f32, x.len / 512 * 768);
    errdefer a.free(y);
    layers.product(x, try net.read(t, 12, 512 * 768), y, 512);
    layers.addBias(y, try net.read(t, 13, 768));
    try position(page, net, y);
    try layers.encode(page, net, y, false);
    return y;
}

pub const Quantizer = struct {
    kernel: V,
    bias: V,
    codebook: V,
    square: [1024]f32,

    pub fn init(a: A, job: *ar.Memory, weights: []const u8, variant: ar.Model) !Quantizer {
        var net = try Archive.open(job, weights, variant);
        defer net.close();
        const kernel = try convWeights(a, &net, 253, 768, 768, 2);
        errdefer a.free(kernel);
        const bias = try net.read(a, 254, 768);
        errdefer a.free(bias);
        const codebook = try net.read(a, 257, 1024 * 768);
        var q = Quantizer{ .kernel = kernel, .bias = bias, .codebook = codebook, .square = undefined };
        for (&q.square, 0..) |*s, i| {
            var sum: f64 = 0;
            for (q.codebook[i * 768 ..][0..768]) |v| sum += v * v;
            s.* = @floatCast(sum);
        }
        return q;
    }
    pub fn deinit(q: *Quantizer, a: A) void {
        a.free(q.codebook);
        a.free(q.bias);
        a.free(q.kernel);
        q.* = undefined;
    }
    pub fn extract(q: *const Quantizer, a: A, page: A, ssl: V) ![]const i64 {
        const frames = ssl.len / (2 * 768);
        const y = try page.alloc(f32, frames * 768);
        defer page.free(y);
        layers.product(ssl[0 .. frames * 1536], q.kernel, y, 1536);
        layers.addBias(y, q.bias);
        const dots = try page.alloc(f32, frames * 1024);
        defer page.free(dots);
        layers.product(y, q.codebook, dots, 768);
        const codes = try a.alloc(i64, frames);
        for (codes, 0..) |*dst, i| {
            var best: f32 = std.math.inf(f32);
            var candidate: i64 = 0;
            // 距离平方中输入本身的平方和对所有候选都一样，可以省去。
            for (dots[i * 1024 ..][0..1024], q.square, 0..) |dot, s, j| {
                const distance = s - 2 * dot;
                if (distance < best) {
                    best = distance;
                    candidate = @intCast(j);
                }
            }
            dst.* = candidate;
        }
        return codes;
    }
};
