//! The standalone player has a fixed palette and view. Editing adds local
//! selection, zoom, tools and the identity of the note held by this stroke.
const std = @import("std");
const ct = @import("cutrans");
pub const tempo = @import("Tempo.zig");
const V = ct.Value;
const Call = ct.Call;
pub fn f(n: anytype) f64 {
    return @floatFromInt(n);
}
fn int(x: f64) i32 {
    return @intFromFloat(x);
}
fn index(x: i32) usize {
    return @intCast(x);
}

pub const max_notes = 65536;
pub fn note(c: ct.Call, beat: f64, duration: f64, pitch: f64, velocity: f64, channel: f64) V {
    const o = c.object() orelse return null;
    if (!c.putNumber(o, "beat", beat) or !c.putNumber(o, "duration", duration) or !c.putNumber(o, "pitch", pitch) or
        !c.putNumber(o, "velocity", velocity) or !c.putNumber(o, "channel", channel)) return null;
    return o;
}

pub const View = struct {
    w: i32,
    h: i32,
    left: i32,
    top: i32,
    low: i32 = 48,
    rows: i32 = 36,
    grid: i32 = 4,
    start: f64 = 0,
    span: f64 = 16,
    k: i32,

    pub fn init(c: Call, s: V, clock: tempo.Clock) View {
        const w = int(c.number(c.request(), "width"));
        const h = int(c.number(c.request(), "height"));
        const k = int(@max(1, @round(c.scale())));
        var r: View = .{ .w = w, .h = h, .k = k, .left = if (w >= 120) @max(42, 30 * k) else 0, .top = if (h >= 80) @max(24, 20 * k) else 0 };
        if (s != null) {
            r.low = int(c.number(s, "lowPitch"));
            r.rows = @min(128 - r.low, int(c.number(s, "rows")));
            r.grid = int(c.number(s, "grid"));
            const beats = clock.visible(c, s);
            r.start = beats.first;
            r.span = beats.span;
        }
        return r;
    }
    pub fn axis(r: View) ct.Canvas.Axis {
        return .{ .a = r.start, .b = r.start + r.span, .start = f(r.left), .end = f(r.w) };
    }
    fn xpos(r: View, beat: f64) i32 {
        return int(@round(@max(-1, @min(r.axis().map(beat), f(r.w + 1)))));
    }
    pub fn snap(r: View, beat: f64) f64 {
        return @round(beat * f(r.grid)) / f(r.grid);
    }
    fn ypos(r: View, row: i32) i32 {
        return r.top + @divTrunc(row * (r.h - r.top), r.rows);
    }

    // Walk back to front on down only. Even a subpixel note has one pixel.
    pub fn hit(r: View, c: Call, notes: V, x: f64, pitch: f64) ?usize {
        var i = c.count(notes);
        while (i > 0) {
            i -= 1;
            const n = c.at(notes, i);
            const b = c.number(n, "beat");
            const end = b + c.number(n, "duration");
            if (end <= r.start or b >= r.start + r.span or c.number(n, "pitch") != pitch) continue;
            const left = @max(r.left, r.xpos(b));
            if (x >= f(left) and x < f(@max(left + 1, r.xpos(end)))) return i;
        }
        return null;
    }
};

const Canvas = struct {
    pixels: [][4]u8,
    w: i32,
    h: i32,
    fn rect(a: Canvas, x: i32, y: i32, end_x: i32, end_y: i32, rgb: u32) void {
        const left = @max(x, 0);
        const right = @min(end_x, a.w);
        if (left >= right) return;
        var j = @max(y, 0);
        const pixel = [4]u8{ @truncate(rgb >> 16), @truncate(rgb >> 8), @truncate(rgb), 255 };
        while (j < @min(end_y, a.h)) : (j += 1) {
            const row = index(j * a.w);
            @memset(a.pixels[row + index(left) .. row + index(right)], pixel);
        }
    }
    fn figures(a: Canvas, x: i32, y: i32, s: []const u8, color: u32, scale: i32) void {
        const keys = "0123456789-#ABCDEFG";
        const font = [_]u16{ 0o75557, 0o26227, 0o71747, 0o71717, 0o55711, 0o74717, 0o74757, 0o71111, 0o75757, 0o75717, 0o00700, 0o57575, 0o25755, 0o65656, 0o34443, 0o65556, 0o74647, 0o74644, 0o34553 };
        for (s, 0..) |ch, k| {
            const mask = font[std.mem.indexOfScalar(u8, keys, ch) orelse continue];
            for (0..15) |bit| {
                if (mask & (@as(u16, 1) << @intCast(14 - bit)) == 0) continue;
                const l = x + @as(i32, @intCast(k * 4 + bit % 3)) * scale;
                const t = y + @as(i32, @intCast(bit / 3)) * scale;
                a.rect(l, t, l + scale, t + scale, color);
            }
        }
    }
    fn label(a: Canvas, x: i32, y: i32, value: i64, color: u32, scale: i32) void {
        var buf: [24]u8 = undefined;
        a.figures(x, y, std.fmt.bufPrint(&buf, "{d}", .{value}) catch return, color, scale);
    }
};
fn name(buf: *[8]u8, pitch: i32) []const u8 {
    const names = [_][]const u8{ "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B" };
    return std.fmt.bufPrint(buf, "{s}{d}", .{ names[index(@mod(pitch, 12))], @divTrunc(pitch, 12) - 1 }) catch "";
}

const player: ct.Canvas.Ink = .{ .background = 0x101824, .stripe = 0x192638, .lane = 0x202f44, .major = 0x526987, .key = 0xc5d4e2, .line = 0x304462, .accent = 0x79c9d3, .onAccent = 0x192638, .control = 0x263951, .text = 0xe3edf7, .warning = 0xf4b758, .trace = 0xffebaf, .disabled = 0x374963, .info = 0x405774 };

pub fn draw(c: Call, sheet: V, settings: V) V {
    const ui = if (settings == null) player else ct.abi.ct_ink(c.raw);
    const notes = c.get(sheet, "notes");
    if (c.kind(notes) != ct.abi.CT_ARRAY) return c.fail("谱面投影需要音符数组");
    const alloc = std.heap.c_allocator;
    const clock = tempo.Clock.read(alloc, c.raw, sheet) catch |err| return c.fail(switch (err) {
        error.InvalidTempo => "谱面投影需要正的初始速度和严格递增的变速点",
        error.OutOfMemory => "无法生成速度图",
    });
    defer clock.deinit(alloc);
    const r = View.init(c, settings, clock);
    const out = c.buffer(index(r.w) * index(r.h) * 4) orelse return c.fail("无法分配钢琴卷帘图像");
    const a: Canvas = .{ .pixels = std.mem.bytesAsSlice([4]u8, out.bytes), .w = r.w, .h = r.h };
    a.rect(0, 0, r.w, r.h, ui.background);
    var buf: [8]u8 = undefined;
    var row: i32 = 0;
    while (row < r.rows) : (row += 1) {
        const pitch = r.low + r.rows - 1 - row;
        const y = r.ypos(row);
        const end = r.ypos(row + 1);
        const black = (@as(u16, 0x54a) >> @intCast(@mod(pitch, 12))) & 1 != 0;
        a.rect(r.left, y, r.w, end, if (black) ui.stripe else ui.lane);
        a.rect(0, y, r.left - 2, end - 1, if (black) ui.disabled else ui.key);
        if (@mod(pitch, 12) == 0) {
            a.rect(r.left, end - 1, r.w, end, ui.info);
            a.rect(0, y, r.left - 2, end - 1, ui.accent);
            const size = @min(2 * r.k, @divTrunc(end - y + 2 * r.k, 5));
            if (size > 0 and r.left != 0) a.figures(5 * r.k, @divTrunc(y + end - 5 * size, 2), name(&buf, pitch), ui.onAccent, size);
        }
    }
    const step = f(r.w - r.left) / r.span;
    const stride: i64 = @intFromFloat(tempo.tickStride(step, f(r.grid)));
    var k = @as(i64, @intFromFloat(@ceil(r.start * f(r.grid) / f(stride)))) * stride;
    while (f(k) <= (r.start + r.span) * f(r.grid)) : (k += stride) {
        const x = r.xpos(f(k) / f(r.grid));
        const beat = @divTrunc(k, r.grid);
        if (@mod(k, r.grid) == 0) {
            const strong = @mod(beat, 4) == 0;
            a.rect(x, if (strong) 0 else r.top, x + 1, r.h, if (strong) ui.major else ui.line);
            if (r.top != 0 and step * (if (strong) @as(f64, 4) else 1) > 45 * f(r.k)) a.label(x + 4 * r.k, @divTrunc(r.top - 10 * r.k, 2), beat + 1, ui.text, 2 * r.k);
        } else if (step / f(r.grid) > 7) a.rect(x, r.top, x + 1, r.h, ui.control);
    }
    const now = c.number(c.request(), "t");
    const segment = clock.atTime(now);
    for (clock.segments[1..]) |change| {
        const x = r.xpos(change.beat);
        if (x >= r.left and r.top != 0) a.rect(x, 0, x + 3 * r.k, r.top, ui.warning);
    }
    if (r.left != 0 and r.top != 0) a.label(if (r.k == 1) 6 else 3 * r.k, @divTrunc(r.top - 10 * r.k, 2), int(@min(9999, @round(segment.bpm))), ui.warning, 2 * r.k);
    const cursor = segment.beats(now);
    const colors = [_]u32{ 0x45c7bc, 0xf3a663, 0xb397f3, 0xe88c96, 0x72baf3, 0x99cd66 };
    const selected = c.index(notes, c.get(settings, "note"));
    var selection: ?[4]i32 = null;
    for (0..c.count(notes)) |i| {
        const n = c.at(notes, i);
        const pitch = c.number(n, "pitch");
        const channel = c.number(n, "channel");
        const vel = c.number(n, "velocity");
        if (!(channel >= 1 and channel <= 16 and pitch >= 0 and pitch <= 127 and vel >= 1 and vel <= 127))
            return c.fail("谱面投影中的通道、音高或力度越界");
        const lane = int(f(r.low + r.rows - 1) - pitch);
        if (lane < 0 or lane >= r.rows) continue;
        const beat = c.number(n, "beat");
        const end = beat + c.number(n, "duration");
        if (end <= r.start or beat >= r.start + r.span) continue;
        const x = @max(r.left, r.xpos(beat));
        const right = @max(x + 1, r.xpos(end) - 1);
        const y = r.ypos(lane);
        const bottom = @max(y + 1, r.ypos(lane + 1) - 1);
        if (i == selected) selection = .{ x, y, right, bottom };
        const color = colors[index(int(channel) - 1) % colors.len];
        // Comparing seconds avoids a round trip at an exact on/off time.
        const active = clock.seconds(beat) <= now and now < clock.seconds(end);
        a.rect(x, y, right, bottom, if (active) 0xffdb7d else color);
        if (bottom > y + 2) a.rect(x, y, x + int(vel * f(right - x) / 127), y + 1, 0xcdf5f5);
        const s = name(&buf, int(pitch));
        const size = @min(2 * r.k, @divTrunc(bottom - y - 2, 5));
        if (size > 0 and right - x >= 4 * size * @as(i32, @intCast(s.len)) + 5 * r.k)
            a.figures(x + 3 * r.k, @divTrunc(y + bottom - 5 * size, 2) + @as(i32, @intFromBool(size > 1)), s, 0x101824, size);
    }
    if (selection) |box| {
        const sx, const sy, const ex, const ey = box;
        a.rect(sx, sy, ex, sy + 1, ui.text);
        a.rect(sx, ey - 1, ex, ey, ui.text);
        a.rect(sx, sy, sx + 1, ey, ui.text);
        a.rect(ex - 1, sy, ex, ey, ui.text);
    }
    const x = r.xpos(cursor);
    if (x >= r.left and x < r.w) {
        a.rect(x, 0, x + r.k, r.h, ui.trace);
        a.rect(x - 3 * r.k, 0, x + 4 * r.k, 4 * r.k, ui.trace);
    }
    return out.value;
}
