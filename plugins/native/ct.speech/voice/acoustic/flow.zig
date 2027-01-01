//! GPT-SoVITS V5 flow-matching decoder. Euler steps and CFG are performed
//! in Zig. The two variants use separate coefficients and the same kernels.
const std = @import("std");
const m = @import("math.zig");
const condition = @import("condition.zig");
const Bank = @import("weights.zig").Bank;
const updates = @import("progress.zig");
const Noise = @import("noise.zig").Noise;
const A = std.mem.Allocator;
const V = []const f32;

pub const Schedule = struct {
    seed: u32,
    steps: usize,
    cfg: f32,
    progress: ?updates.Progress = null,
};

fn ropeTable(a: A, w: *const Bank, n: usize) ![]f32 {
    const r = try a.alloc(f32, n * 64);
    for (0..n) |i| {
        for (w.at(368), 0..) |freq, k| {
            const phase = m.fl(i) * freq;
            r[64 * i + 2 * k] = @cos(phase);
            r[64 * i + 2 * k + 1] = @sin(phase);
        }
    }
    return r;
}

/// In this checkpoint RoPE is applied before the view into attention
/// heads. Only the first 64 channels of the 1024-wide projection rotate.
fn rotate(x: []f32, table: V) void {
    for (0..x.len / 1024) |i| {
        const row = x[i * 1024 ..][0..64];
        const freqs = table[i * 64 ..][0..64];
        for (0..32) |j| {
            const l = row[j * 2];
            const h = row[j * 2 + 1];
            const co = freqs[j * 2];
            const si = freqs[j * 2 + 1];
            row[j * 2] = l * co - h * si;
            row[j * 2 + 1] = h * co + l * si;
        }
    }
}
fn gate(x: []f32, weights: V, update: V) void {
    for (0..x.len / 1024) |i| {
        for (x[i * 1024 ..][0..1024], weights, update[i * 1024 ..][0..1024]) |*v, g, h| v.* += g * h;
    }
}
fn predict(w: *const Bank, a: A, noise: V, static: V, rope: V, time: usize, scratch: []f32, pred: []f32) !void {
    const n = noise.len / 100;
    const width = n * 1024;
    const x = scratch[0..width];
    const h = scratch[width..][0..width];
    const q = scratch[2 * width ..][0..width];
    const k = scratch[3 * width ..][0..width];
    const v = scratch[4 * width ..][0..width];
    const middle = scratch[width..][0 .. 2 * width];
    const aux = scratch[3 * width ..][0 .. 2 * width];

    m.gemm(n, 1024, 100, noise, 100, w.at(362), 712, true, x, 1024, 1, 0);
    m.add(x, static);
    try m.conv(a, x, w.at(364), w.at(365), h, 31, 1, 16);
    m.mish(h, v);
    try m.conv(a, h, w.at(366), w.at(367), q, 31, 1, 16);
    m.mish(q, v);
    m.add(x, q);
    for (0..22) |i| {
        const block = 369 + i * 14;
        const mod = w.at(block)[time * 6144 ..][0..6144];
        m.norm(x, h, mod[1024..2048], mod[0..1024], 1e-6, true);
        w.project(block + 2, h, q);
        w.project(block + 4, h, k);
        w.project(block + 6, h, v);
        rotate(q, rope);
        rotate(k, rope);
        m.DiTHeads.run(.{ .q = q, .k = k, .v = v, .out = h, .scores = scratch[5 * width ..] });
        w.project(block + 8, h, q);
        gate(x, mod[2048..3072], q);

        m.norm(x, v, mod[4096..5120], mod[3072..4096], 1e-6, true);
        w.project(block + 10, v, middle);
        m.gelu(middle, aux, true);
        w.project(block + 12, middle, v);
        gate(x, mod[5120..6144], v);
    }
    // Final modulation is (scale, shift) with no residual gate.
    const mod = w.at(677)[time * 2048 ..][0..2048];
    m.norm(x, h, mod[0..1024], mod[1024..2048], 1e-6, true);
    w.project(679, h, pred);
}

fn chunk(w: *const Bank, a: A, mu: V, prompt: V, cfg: Schedule, rng: *Noise, generated: []f32, base: usize, total: usize) !void {
    const n = mu.len / 512;
    const count = n * 100;
    std.debug.assert(n <= 1000 and count == prompt.len + generated.len);
    const guide = cfg.cfg > 1e-5;
    const positive = try a.alloc(f32, n * 1024);
    defer a.free(positive);
    const negative = try a.alloc(f32, if (guide) n * 1024 else 0);
    defer a.free(negative);
    try condition.cache(w, a, mu, prompt, positive, if (guide) negative else null);
    const rope = try ropeTable(a, w, n);
    defer a.free(rope);
    const x = try a.alloc(f32, count);
    defer a.free(x);
    const forward = try a.alloc(f32, count);
    defer a.free(forward);
    const inverse = try a.alloc(f32, count);
    defer a.free(inverse);
    // The reference implementation samples [100,T], including the prefix
    // that it zeros immediately. Consume those samples for exact seed replay.
    rng.fill(inverse);
    @memset(x[0..prompt.len], 0);
    for (prompt.len / 100..n) |i| {
        for (0..100) |c| x[i * 100 + c] = 0.875 * inverse[c * n + i];
    }
    const scratch = try a.alloc(f32, n * 1024 * 5 + m.DiTHeads.capacity(n));
    defer a.free(scratch);
    const dt = 1 / m.fl(cfg.steps);
    for (0..cfg.steps) |j| {
        const t = j * 32 / cfg.steps;
        try updates.report(cfg.progress, "生成声学频谱", base + j, total);
        try predict(w, a, x, positive, rope, t, scratch, forward);
        if (guide) {
            try predict(w, a, x, negative, rope, t, scratch, inverse);
            for (forward, inverse) |*p, neg| p.* += (p.* - neg) * cfg.cfg;
        }
        for (x[prompt.len..], forward[prompt.len..]) |*sample, velocity| sample.* += dt * velocity;
    }
    @memcpy(generated, x[prompt.len..]);
}

/// mel: channel-major reference [100,T]. Source and target: [T,512].
/// The caller owns the returned [T,100] normalized spectrogram.
pub fn synthesize(w: *const Bank, a: A, source: V, target: V, mel: V, cfg: Schedule) ![]f32 {
    const aligned = @min(mel.len / 100, source.len / 512);
    const ref_len: usize = @min(aligned, 500);
    const limit: usize = @min(640, 1000 - ref_len);
    const original = try a.alloc(f32, ref_len * 100);
    defer a.free(original);
    for (0..ref_len) |i| {
        for (0..100) |c| original[i * 100 + c] = mel[c * (mel.len / 100) + aligned - ref_len + i];
    }
    const ref = source[(aligned - ref_len) * 512 ..][0 .. ref_len * 512];
    const frames = target.len / 512;
    const result = try a.alloc(f32, frames * 100);
    errdefer a.free(result);
    const prompt = try a.alloc(f32, ref_len * 100);
    defer a.free(prompt);
    const combined = try a.alloc(f32, (ref_len + limit) * 512);
    defer a.free(combined);
    var rng = Noise.init(cfg.seed);
    const chunks = (frames + limit - 1) / limit;
    var start: usize = 0;
    while (start < frames) : (start += limit) {
        const take = @min(limit, frames - start);
        const tail: usize = @min(32, ref_len, start);
        const prefix = ref_len - tail;
        @memcpy(prompt[0 .. prefix * 100], original[0 .. prefix * 100]);
        @memcpy(prompt[prefix * 100 ..], result[(start - tail) * 100 ..][0 .. tail * 100]);
        @memcpy(combined[0 .. prefix * 512], ref[0 .. prefix * 512]);
        @memcpy(combined[prefix * 512 ..][0 .. (tail + take) * 512], target[(start - tail) * 512 ..][0 .. (tail + take) * 512]);
        try chunk(w, a, combined[0 .. (ref_len + take) * 512], prompt, cfg, &rng, result[start * 100 ..][0 .. take * 100], (start / limit) * cfg.steps, chunks * cfg.steps);
    }
    return result;
}
