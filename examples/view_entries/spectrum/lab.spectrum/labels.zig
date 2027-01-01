// Compact 5 x 7 instrument display. One byte per column, least significant bit at top.
const Canvas = @import("cutrans").Canvas;
const std = @import("std");

fn glyph(ch: u8) [5]u8 {
    return switch (ch) {
        '0' => .{ 62, 81, 73, 69, 62 },
        '1' => .{ 0, 66, 127, 64, 0 },
        '2' => .{ 98, 81, 73, 73, 70 },
        '3' => .{ 34, 65, 73, 73, 54 },
        '4' => .{ 24, 20, 18, 127, 16 },
        '5' => .{ 39, 69, 69, 69, 57 },
        '6' => .{ 62, 73, 73, 73, 50 },
        '7' => .{ 1, 113, 9, 5, 3 },
        '8' => .{ 54, 73, 73, 73, 54 },
        '9' => .{ 38, 73, 73, 73, 62 },
        'd' => .{ 56, 68, 68, 68, 127 },
        'B' => .{ 127, 73, 73, 73, 54 },
        'H' => .{ 127, 8, 8, 8, 127 },
        'z' => .{ 68, 100, 84, 76, 68 },
        'k' => .{ 127, 16, 40, 68, 0 },
        'F' => .{ 127, 9, 9, 1, 1 },
        'T' => .{ 1, 1, 127, 1, 1 },
        '-' => .{ 8, 8, 8, 8, 8 },
        '.' => .{ 0, 96, 96, 0, 0 },
        else => .{ 0, 0, 0, 0, 0 },
    };
}

fn width(str: []const u8, scale: f64) f64 {
    return scale * @as(f64, @floatFromInt(7 * str.len - 2));
}

fn write(b: Canvas, str: []const u8, left: f64, top: f64, scale: f64, color: u32) void {
    for (str, 0..) |ch, i| {
        for (glyph(ch), 0..) |col, x| {
            for (0..7) |y| {
                if ((col >> @intCast(y)) & 1 != 0) b.panel(.{
                    .x = left + @as(f64, @floatFromInt(i * 7 + x)) * scale,
                    .y = top + @as(f64, @floatFromInt(y)) * scale,
                    .w = scale,
                    .h = scale,
                }, 0, color, 1, 0);
            }
        }
    }
}

fn reading(buf: *[32]u8, val: f64, unit: []const u8) []const u8 {
    const v: u32 = @intFromFloat(@round(@abs(val) * 100));
    const sign: []const u8 = if (val < 0) "-" else "";
    return std.fmt.bufPrint(buf, "{s}{d}.{d:0>2} {s}", .{ sign, v / 100, v % 100, unit }) catch unreachable;
}

pub fn draw(b: Canvas, r: Canvas.Rect, hz: Canvas.Axis, db: Canvas.Axis, probe: f64, value: f64) void {
    if (b.w < 180 or b.h < 120) return;
    const k = @max(1, @round(b.k * 1.25)) / b.k;
    var buf: [32]u8 = undefined;
    const freq = reading(&buf, probe, "Hz");
    const size = @min(1.75, b.w / 200);
    const y = r.y * 0.5 - 3.5 * size;
    write(b, freq, r.x, y, size, b.ink.selected);
    const gap = width(freq, size) + 22;
    const level = reading(&buf, value, "dB");
    const end = r.x + gap + width(level, size);
    if (end < b.w - 4) write(b, level, r.x + gap, y, size, b.ink.text);
    const legend = "FFT 2048";
    if (end + 16 + width(legend, k) < r.x + r.w)
        write(b, legend, r.x + r.w - width(legend, k), y + 3.5 * (size - k), k, b.ink.muted);

    const labels = [_][]const u8{ "20", "50", "100", "200", "500", "1k", "2k", "5k", "10k", "20k" };
    const ticks = [_]f64{ 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000 };
    var next: f64 = r.x - 12;
    for (0..ticks.len) |index| {
        const i = if (hz.a <= hz.b) index else ticks.len - 1 - index;
        const x = hz.map(ticks[i]);
        if (x < r.x or x > r.x + r.w) continue;
        const w = width(labels[i], k);
        if (Canvas.labelFit(&next, b.w - 2, x - w * 0.5, w, 10))
            write(b, labels[i], x - w * 0.5, r.y + r.h + 11, k, b.ink.muted);
    }
    for ([_][]const u8{ "0", "-12", "-24", "-36", "-48", "-60", "-72", "-84" }, 0..) |label, i| {
        if (r.h < k * 84 and i % 2 == 1) continue;
        const x = r.x - 10 - width(label, k);
        if (x >= 0) write(b, label, x, db.map(-12 * @as(f64, @floatFromInt(i))) - 3.5 * k, k, b.ink.muted);
    }
}
