//! Shared polyphase resampling for media processing and voice sources.
//! The caller chooses how to round the final partial sample.
const std = @import("std");
const A = std.mem.Allocator;
const pi = std.math.pi;

fn bessel0(x: f64) f64 {
    var sum: f64 = 1;
    var term: f64 = 1;
    for (1..32) |i| {
        const t = x / (2 * @as(f64, @floatFromInt(i)));
        term *= t * t;
        sum += term;
        if (term < 1e-17) break;
    }
    return sum;
}

// 与原音频路径使用同一 Kaiser 窗 (β=8.6)。先把采样率化为最简整数比，
// 每个输出只计算当前相位对应的系数，省去上采样插零和对零做乘法。
fn kernel(page: A, up: usize, down: usize) ![]f32 {
    const width = @max(up, down);
    const center = width * 10;
    const left = try page.alloc(f64, center + 1);
    defer page.free(left);
    const size = 2 * center + 1;
    const out = try page.alloc(f32, size);
    const scale: f64 = @floatFromInt(width);
    var total: f64 = 0;
    for (left, 0..) |*v, i| {
        const x = @as(f64, @floatFromInt(center - i)) / scale;
        const angle = pi * x;
        v.* = (if (i == center) 1 else @sin(angle) / angle) * bessel0(8.6 * @sqrt(1 - x * x / 100));
        total += v.*;
    }
    total = 2 * total - left[center];
    for (left, 0..) |v, i| {
        out[i] = @as(f32, @floatCast(v / total)) * @as(f32, @floatFromInt(up));
        out[size - 1 - i] = out[i];
    }
    return out;
}

fn convert(a: A, x: []const f32, source: u32, dest: u32, padding: usize, ceil: bool) ![]f32 {
    if (source == 0 or dest == 0 or source > 384000 or dest > 384000) return error.BadSampleRate;
    if (source == dest and padding == 0) return a.dupe(f32, x);
    const common = std.math.gcd(source, dest);
    const up: usize = dest / common;
    const down: usize = source / common;
    const guard = 20 * @max(up, down) + down;
    if (x.len > (std.math.maxInt(usize) - guard) / up) return error.OutOfMemory;
    const n = (x.len * up + (if (ceil) down - 1 else down / 2)) / down;
    const h = try kernel(a, up, down);
    defer a.free(h);
    const radius = h.len / 2;
    const y = try a.alloc(f32, try std.math.add(usize, n, padding));
    @memset(y[n..], 0);
    for (y[0..n], 0..) |*sample, t| {
        var sum: f32 = 0;
        const hi = t * down + radius;
        const first = ((hi -| 2 * radius) + up - 1) / up;
        const end = @min(x.len, hi / up + 1);
        for (first..end) |i| sum += x[i] * h[hi - i * up];
        sample.* = sum;
    }
    return y;
}

/// 输出长度就近取整，适合音频模型分支来回变换。返回由 a 分配的独立数组。
pub fn resampleRate(a: A, mono: []const f32, source: u32, dest: u32) ![]f32 {
    return convert(a, mono, source, dest, 0, false);
}

/// 按 scipy.signal.resample_poly 的约定向上取整，适合导入参考音。
pub fn resampleCeil(a: A, mono: []const f32, source: u32, dest: u32) ![]f32 {
    return convert(a, mono, source, dest, 0, true);
}

/// Pad the converted signal with the requested number of silent samples.
pub fn resamplePadded(a: A, mono: []const f32, source: u32, dest: u32, padding: usize) ![]f32 {
    return convert(a, mono, source, dest, padding, true);
}

test "48 kHz 与 44.1 kHz 往返误差不超过一个采样，脉冲主峰不偏移" {
    const a = std.testing.allocator;
    var samples: [9607]f32 = @splat(0);
    samples[4800] = 1;
    for ([_]usize{ 9001, 9012, 9600, 9607 }) |n| {
        const step = try resampleRate(a, samples[0..n], 48000, 44100);
        defer a.free(step);
        const back = try resampleRate(a, step, 44100, 48000);
        defer a.free(back);
        try std.testing.expect(back.len >= n - 1 and back.len <= n + 1);
        var peak: usize = 0;
        for (back, 0..) |v, i| if (v > back[peak]) {
            peak = i;
        };
        try std.testing.expectEqual(@as(usize, 4800), peak);
    }
}
test "按上游约定保留最后不足一个采样的尾部，拒绝零采样率" {
    const a = std.testing.allocator;
    const short = try resampleCeil(a, &.{ 0.5, 0.4, 0.3, 0.2 }, 48000, 16000);
    defer a.free(short);
    try std.testing.expectEqual(@as(usize, 2), short.len);
    try std.testing.expectError(error.BadSampleRate, resampleRate(a, &.{0}, 0, 48000));
}
test "voice padding comes after the last resampled value" {
    const a = std.testing.allocator;
    const input = [_]f32{ 1, 0, -1, 0.5, 0.25 };
    const y = try resampleCeil(a, &input, 48000, 16000);
    defer a.free(y);
    const padded = try resamplePadded(a, &input, 48000, 16000, 7);
    defer a.free(padded);
    try std.testing.expectEqual(y.len + 7, padded.len);
    try std.testing.expectEqualSlices(f32, y, padded[0..y.len]);
    for (padded[y.len..]) |v| try std.testing.expectEqual(@as(f32, 0), v);
}
