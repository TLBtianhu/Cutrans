//! Symmetric, Hann-windowed FIR. Allocate radius+1 doubles for the
//! half-kernel. The caller supplies linear gains and a 1..384000 Hz rate.
const pi = @import("std").math.pi;

export fn ct_wavefx_radius(rate: u32) u32 {
    return (rate + 249) / 250;
}

fn tap(i: usize, radius: f64, cutoff: f64) f64 {
    if (i == 0) return 2 * cutoff;
    const x: f64 = @floatFromInt(i);
    return @sin(2 * pi * cutoff * x) / (pi * x) * (0.5 + 0.5 * @cos(pi * x / radius));
}

export fn ct_wavefx_kernel(half: [*]f64, rate: u32, low: f64, mid: f64, high: f64) void {
    const n = ct_wavefx_radius(rate);
    const radius: f64 = @floatFromInt(n);
    const hz: f64 = @floatFromInt(rate);
    const a = @min(300 / hz, 0.1);
    const b = @min(3500 / hz, 0.45);
    var norm_a = 2 * a;
    var norm_b = 2 * b;
    for (1..n + 1) |i| {
        norm_a += 2 * tap(i, radius, a);
        norm_b += 2 * tap(i, radius, b);
    }
    // Each low-pass filter has unit DC gain. Combine A, B-A, and I-B.
    for (0..n + 1) |i| {
        half[i] = (low - mid) * tap(i, radius, a) / norm_a + (mid - high) * tap(i, radius, b) / norm_b;
    }
    half[0] += high;
}

export fn ct_wavefx_fir(start: [*]const f32, stride: u32, half: [*]const f64, radius: u32) f32 {
    const center = @as(usize, radius) * stride;
    var sum = half[0] * start[center];
    for (1..radius + 1) |i| {
        const offset = i * stride;
        sum = @mulAdd(f64, half[i], @as(f64, start[center - offset]) + start[center + offset], sum);
    }
    return @floatCast(sum);
}
