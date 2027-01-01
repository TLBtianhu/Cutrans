//! 对齐参考录音的两条采样路径。HuBERT 取 16 kHz，频谱和梅尔谱取 32 kHz。
//! 只给 HuBERT 的输入补静音，长度沿用上游给定的 32000 × 0.3 个样本。
const std = @import("std");
const A = std.mem.Allocator;
const pi = std.math.pi;
extern fn vDSP_DFT_zop_CreateSetup(?*anyopaque, usize, c_int) ?*anyopaque;
extern fn vDSP_DFT_Execute(*anyopaque, [*]const f32, [*]const f32, [*]f32, [*]f32) void;
extern fn vDSP_DFT_DestroySetup(*anyopaque) void;

const rate = @import("../resample.zig");
pub fn resample(a: A, x: []const f32, comptime up: usize, padding: usize) ![]f32 {
    return rate.resamplePadded(a, x, 48000, 16000 * up, padding);
}

fn spectrum(a: A, x: []const f32, comptime n: usize, comptime hop: usize, comptime bins: usize) ![]f32 {
    const plan = vDSP_DFT_zop_CreateSetup(null, n, 1) orelse return error.FourierSetup;
    defer vDSP_DFT_DestroySetup(plan);
    // vDSP can select a different floating-point path at a 64-byte boundary.
    // Keep both spectra independent of the caller's stack placement.
    var samples: [n]f32 align(64) = undefined;
    const zeros: [n]f32 align(64) = @splat(0);
    var real: [n]f32 align(64) = undefined;
    var imag: [n]f32 align(64) = undefined;
    var window: [n]f32 = undefined;
    for (&window, 0..) |*w, i| w.* = 0.5 - 0.5 * @cos(@as(f32, 2 * pi / @as(f32, @floatFromInt(n))) * @as(f32, @floatFromInt(i)));
    const frames = x.len / hop;
    const dest = try a.alloc(f32, bins * frames);
    const pad = (n - hop) / 2;
    for (0..frames) |frame| {
        for (0..n) |i| {
            const raw = frame * hop + i;
            const idx = if (raw < pad) pad - raw else if (raw - pad >= x.len) 2 * x.len - 2 - (raw - pad) else raw - pad;
            samples[i] = window[i] * x[idx];
        }
        vDSP_DFT_Execute(plan, &samples, &zeros, &real, &imag);
        for (0..bins) |k| dest[k * frames + frame] = @sqrt(real[k] * real[k] + imag[k] * imag[k] + 1e-8);
    }
    return dest;
}

// Slaney 梅尔标度。1 kHz 以下等距，以上等比，三角形按频带面积归一化。
fn edges() [102]f64 {
    var hz: [102]f64 = undefined;
    const step = @log(@as(f64, 6.4)) / 27;
    const top = 15 + @log(@as(f64, 16)) / step;
    for (&hz, 0..) |*v, i| {
        const m = top * @as(f64, @floatFromInt(i)) / 101;
        v.* = if (m < 15) m * (200.0 / 3.0) else 1000 * @exp((m - 15) * step);
    }
    return hz;
}

pub const Features = struct {
    spec: []const f32,
    mel: []const f32,
};

pub fn features(a: A, scratch: A, pcm: []const f32) !Features {
    const x = try resample(scratch, pcm, 2, 0);
    defer scratch.free(x);
    const spec = try spectrum(a, x, 2048, 640, 704);
    errdefer a.free(spec);
    const energy = try spectrum(scratch, x, 1280, 320, 641);
    defer scratch.free(energy);
    const frames = x.len / 320;
    const mel = try a.alloc(f32, 100 * frames);
    @memset(mel, 0);
    const hz = edges();
    for (0..100) |ch| {
        const l = hz[ch];
        const c = hz[ch + 1];
        const r = hz[ch + 2];
        const row = mel[ch * frames ..][0..frames];
        for (0..641) |bin| {
            const f = @as(f64, @floatFromInt(bin)) * 25;
            if (f <= l or f >= r) continue;
            const triangle: f32 = @floatCast(@min((f - l) / (c - l), (r - f) / (r - c)));
            const gain: f32 = @floatCast(@as(f64, triangle) * 2 / (r - l));
            for (row, energy[bin * frames ..][0..frames]) |*value, q| value.* += q * gain;
        }
        for (row) |*v| v.* = (@log(@max(1e-5, v.*)) + 12) / 7 - 1;
    }
    return .{ .spec = spec, .mel = mel };
}
