//! V5 static conditioner: four ConvNeXtV2 blocks and the conditioning
//! columns of the input projection. CFG drops *only* the audio reference.
const std = @import("std");
const m = @import("math.zig");
const Bank = @import("weights.zig").Bank;
const A = std.mem.Allocator;
const V = []const f32;

fn positional(x: []f32) void {
    var freq: [256]f32 = undefined;
    for (&freq, 0..) |*f, i| f.* = 1 / std.math.pow(f32, 10000, m.fl(i) / 256);
    for (0..x.len / 512) |i| {
        const frame = x[i * 512 ..][0..512];
        for (freq, 0..) |f, j| {
            frame[j] += @cos(f * m.fl(i));
            frame[j + 256] += @sin(f * m.fl(i));
        }
    }
}
fn depthwise(x: V, y: []f32, kernel: V, bias: V) void {
    const n = x.len / 512;
    for (0..n) |i| {
        const row = y[i * 512 ..][0..512];
        @memcpy(row, bias);
        for (i -| 3..@min(n, i + 4)) |j| {
            const input = x[j * 512 ..][0..512];
            for (row, input, 0..) |*d, v, k| d.* += v * kernel[k * 7 + j + 3 - i];
        }
    }
}
fn response(x: []f32, gamma: V, beta: V) void {
    var g: [1024]f32 = @splat(0);
    for (0..x.len / 1024) |i| {
        for (&g, x[i * 1024 ..][0..1024]) |*d, v| d.* += v * v;
    }
    var total: f32 = 0;
    for (&g) |*d| {
        d.* = @sqrt(d.*);
        total += d.*;
    }
    for (&g) |*d| d.* /= total / 1024 + 1e-6;
    for (0..x.len / 1024) |i| {
        for (x[i * 1024 ..][0..1024], g, gamma, beta) |*d, z, u, v| d.* += u * (d.* * z) + v;
    }
}

fn text(w: *const Bank, a: A, features: V) ![]f32 {
    const x = try a.dupe(f32, features);
    errdefer a.free(x);
    positional(x);
    const h = try a.alloc(f32, x.len);
    defer a.free(h);
    const y = try a.alloc(f32, x.len * 2);
    defer a.free(y);
    const tmp = try a.alloc(f32, y.len);
    defer a.free(tmp);
    for (0..4) |i| {
        const id = 322 + 10 * i;
        depthwise(x, h, w.at(id), w.at(id + 1));
        m.norm(h, h, w.at(id + 2), w.at(id + 3), 1e-6, false);
        w.project(id + 4, h, y);
        m.gelu(y, tmp, false);
        response(y, w.at(id + 6), w.at(id + 7));
        w.project(id + 8, y, h);
        m.add(x, h);
    }
    return x;
}

pub fn cache(w: *const Bank, a: A, features: V, prompt: V, positive: []f32, negative: ?[]f32) !void {
    const frames = features.len / 512;
    const embedded = try text(w, a, features);
    defer a.free(embedded);
    const concat = try a.alloc(f32, frames * 612);
    defer a.free(concat);
    for (0..frames) |i| {
        const row = concat[i * 612 ..][0..612];
        if (i < prompt.len / 100) @memcpy(row[0..100], prompt[i * 100 ..][0..100]) else @memset(row[0..100], 0);
        @memcpy(row[100..], embedded[i * 512 ..][0..512]);
    }
    const projection = w.at(362)[100..];
    m.gemm(frames, 1024, 612, concat, 612, projection, 712, true, positive, 1024, 1, 0);
    m.addRows(positive, w.at(363));
    if (negative) |out| {
        for (0..prompt.len / 100) |i| @memset(concat[i * 612 ..][0..100], 0);
        m.gemm(frames, 1024, 612, concat, 612, projection, 712, true, out, 1024, 1, 0);
        m.addRows(out, w.at(363));
    }
}
