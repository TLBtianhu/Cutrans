//! Both outputs use the same text layout. The final image is straight-alpha RGBA.
const std = @import("std");
const ct = @import("cutrans");
pub const graphics = @import("platform/graphics.zig");
pub const unicode = @import("unicode.zig");
const g = graphics;
const Call = ct.Call;
const V = ct.Value;
const S = []const u8;
const heap = std.heap.c_allocator;
pub fn f(i: anytype) f64 {
    return @floatFromInt(i);
}
pub fn text(c: Call, row: V) S {
    return c.slice(c.get(row, "text")) orelse "";
}
pub fn rgb(c: Call, v: V, key: ct.String) ?u32 {
    const s = c.slice(c.get(v, key)) orelse return null;
    if (s.len != 7 or s[0] != '#') return null;
    for (s[1..]) |ch| if (!std.ascii.isHex(ch)) return null;
    return std.fmt.parseInt(u32, s[1..], 16) catch null;
}
pub fn active(c: Call, rows: V, t: f64) V {
    var lo: usize = 0;
    var hi = c.count(rows);
    while (lo < hi) {
        const mid = (lo + hi) / 2;
        const cue = c.at(rows, mid);
        if (t < c.number(cue, "start")) hi = mid else if (t >= c.number(cue, "end")) lo = mid + 1 else return cue;
    }
    return null;
}
// CoreText uses UTF-16 offsets. Retain a fractional offset during a word.
// Edited or untimed text progresses evenly over the duration of the cue.
fn spoken(c: Call, cue: V, s: S, t: f64) f64 {
    const start = c.number(cue, "start");
    const length = c.number(cue, "end") - start;
    const at = t - start;
    const words = c.get(cue, "words");
    const n = c.count(words);
    const linear = if (length > 0) f(unicode.units(s)) * std.math.clamp(at / length, 0, 1) else 0;
    if (n == 0) return linear;
    var cursor: usize = 0;
    var units: usize = 0;
    var done: f64 = 0;
    for (0..n) |i| {
        const word = c.at(words, i);
        const w = text(c, word);
        const p = std.mem.findPos(u8, s, cursor, w) orelse return linear;
        const begin = units + unicode.units(s[cursor..p]);
        const count = unicode.units(w);
        units = begin + count;
        cursor = p + w.len;
        const a = c.number(word, "start");
        var b = c.number(word, "end");
        if (i + 1 < n) b = @max(b, @min(c.number(c.at(words, i + 1), "start"), b + 0.25));
        if (at >= b) done = f(units) else if (at > a) done = f(begin) + f(count) * (at - a) / (b - a);
        if (at < b) break;
    }
    return done;
}
pub fn caption(c: Call, v: V, ctx: g.Context, cue: V, t: f64, w: f64, h: f64, proof: bool) !void {
    const s = text(c, cue);
    const size = c.number(v, "size") * h / 1080;
    const bottom = if (proof) 0.59 * h else c.number(v, "bottom") * h;
    const pad = size * 0.28;
    const step = size * 1.36;
    const left = c.matches(v, "align", "左");
    const right = c.matches(v, "align", "右");
    const font = c.slice(c.get(v, "font")) orelse return error.Font;
    const color = rgb(c, v, "color") orelse return error.Color;
    const background = rgb(c, v, "boxColor") orelse return error.Color;
    const lit = rgb(c, v, "fillColor") orelse return error.Color;
    const edge = rgb(c, v, "strokeColor") orelse return error.Color;
    const done = if (c.matches(v, "fill", "word")) spoken(c, cue, s, t) else -1;
    const outline = c.number(v, "stroke") * h / 1080;
    const Run = struct { line: g.Line, passed: usize };
    var lines: std.ArrayList(Run) = .empty;
    defer {
        for (lines.items) |run| run.line.deinit();
        lines.deinit(heap);
    }
    var widest: f64 = 0;
    var passed: usize = 0;
    var paragraphs = std.mem.splitScalar(u8, s, '\n');
    while (paragraphs.next()) |p| {
        var typesetter = g.Typesetter.init(p, font, size) orelse return error.Font;
        defer typesetter.deinit();
        while (typesetter.pos < typesetter.length) {
            try lines.ensureUnusedCapacity(heap, 1);
            const line = typesetter.next(w * 0.84) orelse return error.Font;
            lines.appendAssumeCapacity(.{ .line = line, .passed = passed });
            widest = @max(widest, line.width);
        }
        passed += typesetter.length + 1;
    }
    // The proof reserves the top fifth for the editor's status rows.
    const top = if (proof) 0.8 * h else h;
    const scale = @min(1, w * 0.94 / (widest + pad * 2), (top - bottom) / (f(lines.items.len) * step + pad * 2));
    g.save(ctx);
    defer g.restore(ctx);
    g.translate(ctx, 0, bottom);
    g.scale(ctx, scale, scale);
    for (lines.items, 0..) |run, i| {
        const line = run.line;
        const x = if (left) w * 0.08 / scale else if (right) w * 0.92 / scale - line.width else (w / scale - line.width) / 2;
        const y = f(lines.items.len - i - 1) * step;
        g.box(ctx, x - pad, y, line.width + 2 * pad, step, background, c.number(v, "box"));
        const base = y + size * 0.34;
        if (outline > 0) line.draw(ctx, x, base, edge, 1, 2 * outline);
        line.draw(ctx, x, base, color, 1, 0);
        const local = done - f(run.passed);
        if (local > 0) {
            const index = std.math.clamp(local, f(line.first), f(line.end));
            const lower: usize = @intFromFloat(index);
            const a = line.offset(lower);
            const b = line.offset(lower + 1);
            g.save(ctx);
            defer g.restore(ctx);
            g.clip(ctx, .{ .x = x - pad, .y = y, .w = pad + a + (b - a) * (index - @floor(index)), .h = step });
            line.draw(ctx, x, base, lit, 1, 0);
        }
    }
}

pub fn paint(c: Call, v: V) V {
    const w = c.number(c.request(), "width");
    const h = c.number(c.request(), "height");
    if (!(w >= 1 and h >= 1 and w * h <= 0x1p51)) return c.fail("字幕图像尺寸无效");
    const width: usize = @intFromFloat(w);
    const height: usize = @intFromFloat(h);
    const t = c.number(c.request(), "t");
    const out = c.buffer(width * height * 4) orelse return c.fail("分配字幕帧失败");
    const cue = active(c, c.get(v, "cues"), t);
    if (cue == null) return out.value;
    {
        const ctx = g.bitmap(out.bytes, width, height, true) orelse return c.fail("创建字幕画布失败");
        defer g.release(ctx);
        caption(c, v, ctx, cue, t, w, h, false) catch return c.fail("字幕文字排版失败");
    }
    const pixels = std.mem.bytesAsSlice([4]u8, out.bytes);
    for (pixels) |*p| {
        const a: u32 = p[3];
        if (a > 0 and a < 255) for (p[0..3]) |*channel| {
            channel.* = @intCast(@min(255, (@as(u32, channel.*) * 255 + a / 2) / a));
        };
    }
    return out.value;
}
