//! HSL with fixed saturation. Only hue and lightness belong to the composition.
const ct = @import("cutrans");
const C = ct.Canvas;
const R = C.Rect;
const V = ct.Value;
const Point = C.Point;

pub const Mode = enum {
    mix,
    overview,
    tiles,

    fn binding(self: Mode) ct.String {
        return if (self == .tiles) "sector" else "arc";
    }
};

fn clamp(x: f64) f64 {
    return @max(0, @min(1, x));
}

fn channel(h: f64, light: f64) u32 {
    const peak = clamp(@abs(@mod(h / 60, 6.0) - 3) - 1);
    const chroma = 0.68 * (1 - @abs(2 * light - 1));
    return @intFromFloat(255 * clamp(light + chroma * (peak - 0.5)) + 0.5);
}

fn color(h: f64, l: f64) u32 {
    return (channel(h, l) << 16) | (channel(h - 120, l) << 8) | channel(h + 120, l);
}

pub fn sample(h: f64, l: f64) [4]u32 {
    return .{ color(h, 0.88 + 0.1 * l), color(h, l), color(h, 0.4 * l), color(h + 180, 0.55) };
}

pub fn hex(rgb: u32) [7:0]u8 {
    var s = "#000000".*;
    for (0..6) |i| s[i + 1] = "0123456789ABCDEF"[(rgb >> @intCast(20 - 4 * i)) & 15];
    return s;
}

const Arc = struct {
    middle: f64,
    span: f64,

    fn read(c: ct.Call, view: V, mode: Mode) Arc {
        const a = c.get(view, mode.binding());
        return .{ .middle = c.number(a, "middle"), .span = c.number(a, "span") };
    }

    fn hue(a: Arc, x: f64) f64 {
        return @mod(a.middle + (x - 0.5) * a.span, 360);
    }

    fn location(a: Arc, h: f64) f64 {
        return 0.5 + (@mod(h - a.middle + 180, 360) - 180) / a.span;
    }
};

const columns = 12;
const col_width = 1.0 / @as(f64, columns);
const rows = 6;
const row_height = 1.0 / @as(f64, rows);
const Layout = struct {
    pan: R,
    less: R,
    more: R,
    field: R,
    chips: R,

    fn init(w: f64, h: f64) Layout {
        const gap = @min(10, w * 0.03, h * 0.04);
        const button = @min(32, w / 8, h / 6);
        const top = button + 2 * gap;
        const bottom = @min(86, h * 0.20);
        return .{
            .pan = .{ .x = gap, .y = gap, .w = w - 2 * button - 4 * gap, .h = button },
            .less = .{ .x = w - 2 * (gap + button), .y = gap, .w = button, .h = button },
            .more = .{ .x = w - gap - button, .y = gap, .w = button, .h = button },
            .field = .{ .x = gap, .y = top, .w = w - 2 * gap, .h = h - top - bottom - 2 * gap },
            .chips = .{ .x = gap, .y = h - gap - bottom, .w = w - 2 * gap, .h = bottom },
        };
    }

    fn action(l: Layout, p: Point, mode: Mode) ct.String {
        if (C.hitRect(p, l.pan)) return "pan";
        if (C.hitRect(p, l.less)) return "less";
        if (C.hitRect(p, l.more)) return "more";
        if (mode != .overview and C.hitRect(p, l.field)) return "pick";
        return "idle";
    }
};

fn rect(r: R, x: f64, y: f64, w: f64, h: f64) R {
    return .{ .x = r.x + r.w * x, .y = r.y + r.h * y, .w = r.w * w, .h = r.h * h };
}

fn inset(r: R, gap: f64) R {
    return .{ .x = r.x + gap, .y = r.y + gap, .w = r.w - 2 * gap, .h = r.h - 2 * gap };
}

fn navigator(b: *const C, l: Layout, a: Arc) void {
    const r = l.pan;
    // Adjacent translucent panels need integer pixel boundaries to avoid seams.
    const first: usize = @intFromFloat(@round(r.x * b.k));
    const end: usize = @intFromFloat(@round((r.x + r.w) * b.k));
    for (first..end) |i| {
        const left = @as(f64, @floatFromInt(i)) / b.k;
        const h = 360 * (left + 0.5 / b.k - r.x) / r.w;
        const x = a.location(h);
        b.panel(.{ .x = left, .y = r.y, .w = 1 / b.k, .h = r.h }, 0, color(h, 0.52), if (x >= 0 and x < 1) 1 else 0.23, 0);
    }
    const middle = r.x + r.w * a.middle / 360;
    b.panel(.{ .x = middle - 2, .y = r.y, .w = 4, .h = r.h }, 2, 0x152021, 1, 0);
    b.panel(.{ .x = middle - 1, .y = r.y, .w = 2, .h = r.h }, 1, 0xffffff, 1, 0);
    for ([_]R{ l.less, l.more }, 0..) |button, i| {
        b.panel(button, 6, b.ink.control, 1, 0);
        const ink = if ((i == 0 and a.span >= 360) or (i == 1 and a.span <= 20)) b.ink.muted else b.ink.text;
        b.panel(rect(button, 0.25, 0.465, 0.5, 0.07), 1, ink, 1, 0);
        if (i == 1) b.panel(rect(button, 0.465, 0.25, 0.07, 0.5), 1, ink, 1, 0);
    }
}

// Five pixels per row, with a separate glyph for the leading #.
fn label(b: *const C, r: R, rgb: u32) void {
    const glyphs = [_][7]u8{
        .{ 14, 17, 19, 21, 25, 17, 14 }, .{ 4, 12, 4, 4, 4, 4, 14 },
        .{ 14, 17, 1, 2, 4, 8, 31 },     .{ 30, 1, 1, 14, 1, 1, 30 },
        .{ 2, 6, 10, 18, 31, 2, 2 },     .{ 31, 16, 16, 30, 1, 1, 30 },
        .{ 14, 16, 16, 30, 17, 17, 14 }, .{ 31, 1, 2, 4, 8, 8, 8 },
        .{ 14, 17, 17, 14, 17, 17, 14 }, .{ 14, 17, 17, 15, 1, 1, 14 },
        .{ 14, 17, 17, 31, 17, 17, 17 }, .{ 30, 17, 17, 30, 17, 17, 30 },
        .{ 15, 16, 16, 16, 16, 16, 15 }, .{ 30, 17, 17, 17, 17, 17, 30 },
        .{ 31, 16, 16, 30, 16, 16, 31 }, .{ 31, 16, 16, 30, 16, 16, 16 },
        .{ 10, 10, 31, 10, 31, 10, 10 },
    };
    const k = @floor(@min(2, r.w / 47, r.h / 12) * b.k) / b.k;
    if (k == 0) return;
    const left = @round((r.x + (r.w - 41 * k) / 2) * b.k) / b.k;
    const top = @round((r.y + (r.h - 7 * k) / 2) * b.k) / b.k;
    const brightness = 299 * (rgb >> 16) + 587 * ((rgb >> 8) & 255) + 114 * (rgb & 255);
    const ink: u32 = if (brightness > 128000) 0x0c1515 else 0xffffff;
    for (0..7) |i| {
        const glyph = glyphs[if (i == 0) 16 else (rgb >> @intCast(24 - 4 * i)) & 15];
        for (glyph, 0..) |bits, j| {
            for (0..5) |col| {
                if (bits & (@as(u8, 16) >> @intCast(col)) == 0) continue;
                const x = left + k * @as(f64, @floatFromInt(6 * i + col));
                const y = top + k * @as(f64, @floatFromInt(j));
                b.panel(.{ .x = x, .y = y, .w = k, .h = k }, 0, ink, 1, 0);
            }
        }
    }
}

fn cells(b: *const C, r: R, a: Arc) void {
    const gap = @min(2, r.w / 100, r.h / 50);
    for (0..columns) |i| {
        const x = @as(f64, @floatFromInt(i)) / columns;
        for (0..rows) |j| {
            const y = @as(f64, @floatFromInt(j)) / rows;
            const rgb = color(a.hue(x + 0.5 * col_width), 1 - y - 0.5 * row_height);
            b.panel(inset(rect(r, x, y, col_width, row_height), gap), 5, rgb, 1, 0);
        }
    }
}

fn gradient(b: *const C, r: R, a: Arc) void {
    const left: usize = @intFromFloat(r.x * b.k);
    const right: usize = @intFromFloat((r.x + r.w) * b.k);
    const top: usize = @intFromFloat(r.y * b.k);
    const end: usize = @intFromFloat((r.y + r.h) * b.k);
    for (top..end) |j| {
        const light = 1 - clamp(((@as(f64, @floatFromInt(j)) + 0.5) / b.k - r.y) / r.h);
        for (left..right) |i| {
            const hue = a.hue(((@as(f64, @floatFromInt(i)) + 0.5) / b.k - r.x) / r.w);
            const rgb = color(hue, light);
            b.pixels[(j * b.width + i) * 4 ..][0..4].* = .{ @truncate(rgb >> 16), @truncate(rgb >> 8), @truncate(rgb), 255 };
        }
    }
}

pub fn draw(c: ct.Call, values: V, view: V, mode: Mode) V {
    const b = C.init(c) orelse return null;
    const t = b.targets(c) orelse return null;
    const l = Layout.init(b.w, b.h);
    const arc = Arc.read(c, view, mode);
    const hue = c.number(values, "hue");
    const light = c.number(values, "light");
    navigator(&b, l, arc);
    if (mode == .tiles) cells(&b, l.field, arc) else gradient(&b, l.field, arc);
    const x = arc.location(hue);
    if (x >= 0 and x <= 1 and (mode != .mix or c.number(view, "mark") != 0)) {
        const pos = rect(l.field, x, 1 - light, 0, 0);
        const ring = inset(pos, -@min(10, l.field.h / 10));
        b.panel(ring, 10, 0x101820, 0.8, 4);
        b.panel(inset(ring, 1), 10, 0xffffff, 1, 2);
    }
    for (sample(hue, light), 0..) |rgb, i| {
        const chip = rect(l.chips, @as(f64, @floatFromInt(i)) / 4, 0, 0.25, 1);
        b.panel(chip, 0, rgb, 1, 0);
        label(&b, chip, rgb);
    }
    if (!t.add(.{ .key = "middle", .action = "drag", .rect = l.pan, .label = "色相中心", .value = c.num(arc.middle), .unit = "°" })) return null;
    if (!t.add(.{ .key = "span", .action = "out", .rect = l.less, .label = "缩小", .value = c.num(arc.span), .unit = "°" })) return null;
    if (!t.add(.{ .key = "span", .action = "in", .rect = l.more, .label = "放大", .value = c.num(arc.span), .unit = "°" })) return null;
    if (mode != .overview and !t.add(.{ .key = "base", .action = "pick", .rect = l.field, .label = "主色", .value = c.str(&hex(color(hue, light))) })) return null;
    return t.output();
}

fn step(x: f64, n: f64) f64 {
    return (@min(n - 1, @floor(x * n)) + 0.5) / n;
}

pub fn interact(c: ct.Call, values: V, view: V, event: V, gesture: V, mode: Mode) V {
    const reply = c.object() orelse return null;
    const l = Layout.init(c.number(event, "width") / c.scale(), c.number(event, "height") / c.scale());
    const p = C.point(c, event);
    const a = Arc.read(c, view, mode);
    var g = gesture;
    if (c.matches(event, "phase", "down")) {
        g = c.object() orelse return null;
        if (!c.putText(g, "tool", l.action(p, mode)) or !c.putNumber(g, "span", a.span)) return null;
        c.put(reply, "gesture", g);
    }
    if (c.matches(g, "tool", "idle")) return reply;
    if (c.matches(g, "tool", "pick")) {
        const x = clamp((p.x - l.field.x) / l.field.w);
        const y = clamp((p.y - l.field.y) / l.field.h);
        const next = c.clone(values) orelse return null;
        if (!c.putNumber(next, "hue", a.hue(if (mode == .tiles) step(x, columns) else x))) return null;
        if (!c.putNumber(next, "light", 1 - (if (mode == .tiles) step(y, rows) else y))) return null;
        c.put(reply, "values", next);
    } else {
        const next = c.clone(view) orelse return null;
        const range = c.clone(c.get(view, mode.binding())) orelse return null;
        if (c.matches(g, "tool", "pan")) {
            if (!c.putNumber(range, "middle", 360 * clamp((p.x - l.pan.x) / l.pan.w))) return null;
        } else {
            const span = c.number(g, "span");
            const zoom = if (c.matches(g, "tool", "more")) span / 2 else span * 2;
            if (!c.putNumber(range, "span", @min(360, @max(20, zoom)))) return null;
        }
        c.put(next, mode.binding(), range);
        c.put(reply, "view", next);
    }
    return reply;
}
