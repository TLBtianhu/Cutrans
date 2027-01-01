//! One unpadded speaker at a time. All positions in the reference, text
//! and semantic sequences are valid. The only partial mask arises after
//! changing speed, where WaveNet may see one extra zero frame.
const std = @import("std");
const m = @import("math.zig");
const Bank = @import("weights.zig").Bank;
const A = std.mem.Allocator;
const V = []const f32;

pub fn style(w: *const Bank, a: A, spec: V) ![512]f32 {
    const n = spec.len / 704;
    const input = try a.alloc(f32, spec.len);
    defer a.free(input);
    for (0..n) |i| {
        for (0..704) |j| input[i * 704 + j] = spec[j * n + i];
    }
    const x = try w.layer(a, 235, input);
    defer a.free(x);
    const h = try a.alloc(f32, x.len);
    defer a.free(h);
    const tmp = try a.alloc(f32, x.len * 2);
    defer a.free(tmp);
    m.mish(x, tmp);
    w.project(237, x, h);
    m.mish(h, tmp);
    for ([_]usize{ 239, 241 }) |id| {
        try w.conv(a, id, h, tmp, 5);
        for (0..n) |i| {
            const row = tmp[i * 256 ..][0..256];
            for (h[i * 128 ..][0..128], row[0..128], row[128..]) |*v, l, r| v.* += l / (1 + @exp(-r));
        }
    }
    try attend(w, a, 243, 128, 2, h, h, x, 1.0 / @sqrt(128.0), null);
    m.add(h, x);
    const z = try w.layer(a, 251, h);
    defer a.free(z);
    var result: [512]f32 = @splat(0);
    for (0..n) |i| {
        for (&result, z[i * 512 ..][0..512]) |*dst, v| dst.* += v / m.fl(n);
    }
    return result;
}
fn attend(w: *const Bank, a: A, id: usize, dim: usize, heads: usize, x: V, context: V, out: []f32, scale: f32, relative: ?m.Relative) !void {
    const q = try w.layer(a, id, x);
    defer a.free(q);
    const k = try w.layer(a, id + 2, context);
    defer a.free(k);
    const v = try w.layer(a, id + 4, context);
    defer a.free(v);
    const buf = try a.alloc(f32, q.len);
    defer a.free(buf);
    try m.attention(a, q, k, v, buf, dim, heads, scale, relative);
    w.project(id + 6, buf, out);
}

/// Each encoder has grouped attention, norm1, FFN, norm2 weights.
fn encode(w: *const Bank, a: A, start: usize, count: usize, x: []f32) !void {
    const n1 = start + 10 * count;
    const ff = n1 + 2 * count;
    const n2 = ff + 4 * count;
    const y = try a.alloc(f32, x.len);
    defer a.free(y);
    const h = try a.alloc(f32, x.len * 4);
    defer a.free(h);
    for (0..count) |i| {
        const att = start + 10 * i;
        try attend(w, a, att + 2, 192, 2, x, x, y, 1.0 / @sqrt(96.0), .{ .keys = w.at(att), .values = w.at(att + 1) });
        m.add(x, y);
        m.norm(x, x, w.at(n1 + 2 * i), w.at(n1 + 2 * i + 1), 1e-5, false);
        try w.conv(a, ff + 4 * i, x, h, 3);
        for (h) |*v| v.* = @max(v.*, 0);
        try w.conv(a, ff + 4 * i + 2, h, y, 3);
        m.add(x, y);
        m.norm(x, x, w.at(n2 + 2 * i), w.at(n2 + 2 * i + 1), 1e-5, false);
    }
}
fn content(w: *const Bank, a: A, codes: []const i64, phones: []const i64, ge: V) ![]f32 {
    // Codebook expansion and 25 -> 50 Hz nearest-neighbour resampling.
    const z = try a.alloc(f32, codes.len * 2 * 768);
    defer a.free(z);
    const embeddings = w.at(257);
    for (codes, 0..) |tok, i| {
        const v = embeddings[@as(usize, @intCast(tok)) * 768 ..][0..768];
        @memcpy(z[(2 * i) * 768 ..][0..768], v);
        @memcpy(z[(2 * i + 1) * 768 ..][0..768], v);
    }
    const x = try w.layer(a, 0, z);
    errdefer a.free(x);
    try encode(w, a, 2, 3, x);

    const text = try a.alloc(f32, phones.len * 192);
    defer a.free(text);
    for (phones, 0..) |ph, i| {
        @memcpy(text[i * 192 ..][0..192], w.at(164)[@as(usize, @intCast(ph)) * 192 ..][0..192]);
    }
    try encode(w, a, 56, 6, text);

    // Multi-reference timbre encoder (MRTE).
    const ssl = try w.layer(a, 173, x);
    defer a.free(ssl);
    const ctx = try w.layer(a, 175, text);
    defer a.free(ctx);
    const attention = try a.alloc(f32, ssl.len);
    defer a.free(attention);
    try attend(w, a, 165, 512, 4, ssl, ctx, attention, 1.0 / @sqrt(128.0), null);
    m.add(attention, ssl);
    m.addRows(attention, ge);
    w.project(177, attention, x);
    try encode(w, a, 179, 3, x);
    return x;
}
fn linearResample(input: V, output: []f32) void {
    const n = input.len / 192;
    const len = output.len / 192;
    const scale = m.fl(n) / m.fl(len);
    for (0..len) |i| {
        const pos = @max(0, scale * (m.fl(i) + 0.5) - 0.5);
        const left = @min(n - 1, @as(usize, @intFromFloat(pos)));
        const right = @min(n - 1, left + 1);
        const frac = pos - m.fl(left);
        for (output[i * 192 ..][0..192], input[left * 192 ..][0..192], input[right * 192 ..][0..192]) |*d, l, r| d.* = l * (1 - frac) + r * frac;
    }
}
fn waveNet(w: *const Bank, a: A, signal: V, ge: V, valid: usize) ![]f32 {
    const x = try w.layer(a, 261, signal);
    defer a.free(x);
    const mask = valid * 512;
    @memset(x[mask..], 0);
    const cond = try w.layer(a, 311, ge);
    defer a.free(cond);
    const skip = try a.alloc(f32, x.len);
    defer a.free(skip);
    @memset(skip, 0);
    const twice = try a.alloc(f32, x.len * 2);
    defer a.free(twice);
    const acts = try a.alloc(f32, x.len);
    defer a.free(acts);
    const gate = try a.alloc(f32, x.len);
    defer a.free(gate);
    const n = x.len / 512;
    for (0..8) |i| {
        try w.conv(a, 263 + i * 3, x, twice, 5);
        const g = cond[i * 1024 ..][0..1024];
        for (0..n) |j| {
            const row = twice[j * 1024 ..][0..1024];
            for (0..512) |k| {
                acts[j * 512 + k] = row[k] + g[k];
                gate[j * 512 + k] = -(row[k + 512] + g[k + 512]);
            }
        }
        m.tanh(acts);
        m.exp(gate);
        for (acts, gate) |*v, h| v.* *= 1 / (1 + h);
        if (i == 7) {
            w.project(287 + i * 3, acts, twice[0..skip.len]);
            m.add(skip, twice[0..skip.len]);
        } else {
            w.project(287 + i * 3, acts, twice);
            for (0..n) |j| {
                const row = twice[j * 1024 ..][0..1024];
                m.add(x[j * 512 ..][0..512], row[0..512]);
                m.add(skip[j * 512 ..][0..512], row[512..]);
            }
            @memset(x[mask..], 0);
        }
    }
    @memset(skip[mask..], 0);
    const out = try w.layer(a, 314, skip);
    @memset(out[mask..], 0);
    return out;
}
fn sped(n: usize, speed: f64) usize {
    if (speed == 1) return n;
    return @as(usize, @intFromFloat(@as(f64, @floatFromInt(n)) / speed)) + 1;
}
pub fn decode(w: *const Bank, a: A, codes: []const i64, phones: []const i64, ge: V, speed: f64) ![]f32 {
    const encoded = try content(w, a, codes, phones, ge);
    defer a.free(encoded);
    const frames = sped(codes.len * 2, speed);
    const resampled = try a.alloc(f32, frames * 192);
    defer a.free(resampled);
    if (speed == 1) @memcpy(resampled, encoded) else linearResample(encoded, resampled);
    const x = try w.layer(a, 259, resampled);
    defer a.free(x);
    m.leaky(x, 0.01);
    const signal = try a.alloc(f32, frames * 2 * 512);
    defer a.free(signal);
    for (0..frames) |i| {
        const v = x[i * 512 ..][0..512];
        @memcpy(signal[(i * 2) * 512 ..][0..512], v);
        @memcpy(signal[(i * 2 + 1) * 512 ..][0..512], v);
    }
    return waveNet(w, a, signal, ge, sped(codes.len * 4, speed));
}
