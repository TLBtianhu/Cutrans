//! Read-only monitor. Group a large output layout into contiguous ranges.
const std = @import("std");
const ct = @import("cutrans");
const ui = @import("console");
const fp = ui.fp;
const fmt = ui.fmt;

pub fn play(c: ct.Call, audio: ct.Value) ct.Value {
    const ink = ct.Canvas.Ink{ .background = 0x0e151e, .stripe = 0x141e2a, .control = 0x2d3d4e, .text = 0xe4edf7, .muted = 0x9daec1, .accent = 0x61e4c5, .selected = 0xffc27c, .@"error" = 0xff786d };
    const p = ui.Canvas.open(c, audio, ink, false, false) orelse return c.fail("无法创建混音台画布，请检查取样窗口和音频");
    defer p.close();
    const pcm = p.pcm;
    var s: [100]u8 = undefined;
    p.label(85, 27, 148, 15, ink.text, "输出波形与峰值");
    p.label(491, 27, 266, 12, ink.muted, fmt(&s, "%u 路   ·   %u Hz   ·   前瞻 %u 帧", .{ pcm.channels, pcm.window.rate, pcm.latency }));
    p.box(14, 53, 325, 262, 6, ink.stripe);
    for (0..5) |i| p.box(27, 76 + 54 * fp(i), 300, 1, 0, ink.control);
    var peak: [12]f64 = @splat(0);
    const rows: usize = @min(12, pcm.channels);
    for (0..300) |i| {
        const from = i * pcm.window.frames / 300;
        const to = (i + 1) * pcm.window.frames / 300;
        var lo: f64 = 1;
        var hi: f64 = -1;
        for (from..@max(from + 1, to)) |f| {
            for (0..pcm.channels) |ch| {
                const v: f64 = pcm.samples.?[f * pcm.channels + ch];
                const slot = ((ch + 1) * rows - 1) / pcm.channels;
                peak[slot] = @max(peak[slot], @abs(v));
                hi = @max(hi, v);
                lo = @min(lo, v);
            }
        }
        hi = std.math.clamp(hi, -1, 1);
        lo = std.math.clamp(lo, -1, 1);
        p.box(27 + fp(i), 184 - 108 * hi, 1, @max(1, 108 * (hi - lo)), 0, ink.accent);
    }
    const pitch = @min(38, 252 / fp(rows));
    for (0..rows) |i| {
        const lo = i * pcm.channels / rows + 1;
        const hi = (i + 1) * pcm.channels / rows;
        const y = 184 + pitch * (fp(i) - fp(rows - 1) * 0.5);
        p.label(387, y, 68, 11, ink.text, if (lo == hi) fmt(&s, "%02zu", .{lo}) else fmt(&s, "%zu–%zu", .{ lo, hi }));
        p.peakBar(428, y, 145, peak[i]);
        p.peakLabel(605, y, 51, peak[i]);
    }
    p.label(176, 339, 278, 11, ink.muted, fmt(&s, "%u 帧   ·   %.2f ms", .{ pcm.window.frames, 1000 * fp(pcm.window.frames) / fp(pcm.window.rate) }));
    p.label(488, 339, 275, 11, ink.muted, "峰值  /  dBFS     红色表示达到满幅");
    return p.result(c);
}
