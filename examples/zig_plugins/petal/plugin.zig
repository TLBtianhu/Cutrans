const std = @import("std");
const ct = @import("cutrans");
const Value = ct.Value;
const Canvas = ct.Canvas;
const Point = Canvas.Point;

fn center(c: ct.Call, row: Value, w: f64, h: f64) Point {
    return .{ .x = w * c.number(row, "x") / 100, .y = h * c.number(row, "y") / 100 };
}

// Pixel coordinates stay relative to the whole artwork even for a region request.
const Sheet = struct {
    area: ct.Region,
    pixels: []u8,

    fn edge(x: f64, length: anytype) usize {
        return @intFromFloat(@max(0, @min(x, @as(f64, @floatFromInt(length)))));
    }

    fn ellipse(b: Sheet, p: Point, rx: f64, ry: f64, angle: f64, rgb: u32) void {
        const c = @cos(angle);
        const s = @sin(angle);
        const x0 = p.x - @as(f64, @floatFromInt(b.area.x));
        const y0 = p.y - @as(f64, @floatFromInt(b.area.y));
        const dx = @abs(c * rx) + @abs(s * ry) + 1;
        const dy = @abs(s * rx) + @abs(c * ry) + 1;
        const w: usize = @intCast(b.area.width);
        const from = edge(x0 - dx, b.area.width);
        const until = edge(x0 + dx, b.area.width);
        for (edge(y0 - dy, b.area.height)..edge(y0 + dy, b.area.height)) |y| {
            const v = @as(f64, @floatFromInt(y)) + 0.5 - y0;
            for (from..until) |x| {
                const u = @as(f64, @floatFromInt(x)) + 0.5 - x0;
                const a = (u * c + v * s) / rx;
                const d = (v * c - u * s) / ry;
                const alpha = @min(1, 0.5 + (1 - a * a - d * d) * @min(rx, ry) * 0.5);
                if (alpha <= 0) continue;
                const pixel = b.pixels[4 * (y * w + x) ..][0..4];
                inline for (0..3) |i| {
                    const fg: f64 = @floatFromInt((rgb >> ((2 - i) * 8)) & 255);
                    const bg: f64 = @floatFromInt(pixel[i]);
                    pixel[i] = @intFromFloat(bg + (fg - bg) * alpha + 0.5);
                }
            }
        }
    }

    fn sky(b: Sheet, w: f64, h: f64) void {
        const width: usize = @intCast(b.area.width);
        for (0..@intCast(b.area.height)) |y| {
            const t = @as(f64, @floatFromInt(y + @as(usize, @intCast(b.area.y)))) / h;
            const color: [4]u8 = .{ @intFromFloat(18 + 7 * t), @intFromFloat(27 + 39 * t), @intFromFloat(56 + 14 * t), 255 };
            for (0..width) |x| b.pixels[4 * (y * width + x) ..][0..4].* = color;
        }
        const scale = @min(w, h);
        // Fixed low-discrepancy sequence, independent of call order or crop.
        for (1..73) |i| {
            const n: f64 = @floatFromInt(i);
            const p = Point{ .x = @mod(n * 0.754877666, 1) * w, .y = @mod(n * 0.569840291, 1) * h };
            const radius = 0.002 * scale;
            if (i % 11 == 0) {
                b.ellipse(p, 4 * radius, radius, 0, 0xffe3a1);
                b.ellipse(p, radius, 6 * radius, 0, 0xffe3a1);
            } else {
                b.ellipse(p, radius, radius, 0, 0x81afb3);
            }
        }
    }

    fn stem(b: Sheet, p: Point, h: f64, r: f64, side: f64) void {
        const width = @max(0.75, r * 0.024);
        const length = h - p.y;
        const steps: usize = @intFromFloat(@ceil((length + r * 0.36) / width));
        const top = @as(f64, @floatFromInt(b.area.y)) - p.y;
        const step = length / @as(f64, @floatFromInt(steps));
        const start = edge((top - width - 1) / step, steps + 1);
        const end = edge((top + @as(f64, @floatFromInt(b.area.height)) + width + 1) / step + 1, steps + 1);
        for (start..end) |i| {
            const t = @as(f64, @floatFromInt(i)) / @as(f64, @floatFromInt(steps));
            const node = Point{ .x = p.x + side * r * 0.36 * t * t, .y = p.y + length * t };
            b.ellipse(node, width, width, 0, 0x8fbfa1);
        }
        for (0..3) |i| {
            const y = r * (1.55 + @as(f64, @floatFromInt(i)) * 0.68);
            if (y > length + 0.4 * r) break;
            const sign = if (i % 2 == 0) side else -side;
            const x = p.x + side * r * 0.36 * (y / length) * (y / length);
            const leaf = Point{ .x = x + sign * r * 0.41, .y = p.y + y - r * 0.32 };
            b.ellipse(leaf, r * 0.56, r * 0.17, -sign * 0.66, if (i == 1) 0x64ad93 else 0x388278);
            b.ellipse(leaf, r * 0.50, r * 0.014, -sign * 0.66, 0x96c4a3);
        }
    }

    fn flower(b: Sheet, c: ct.Call, row: Value, p: Point, r: f64) void {
        const colors: [2]u32 = if (c.matches(row, "hue", "杏黄"))
            .{ 0xed8b35, 0xffcb65 }
        else if (c.matches(row, "hue", "鸢尾"))
            .{ 0x7564bd, 0xc1adff }
        else if (c.matches(row, "hue", "白瓷"))
            .{ 0x89c6cb, 0xe8f7eb }
        else
            .{ 0xce456c, 0xff8a89 };
        const count = c.number(row, "petals");
        for (0..@intFromFloat(count)) |i| {
            const a = (@as(f64, @floatFromInt(i)) + 0.18) * 2 * std.math.pi / count;
            const tip = Point{ .x = p.x + r * 0.56 * @cos(a), .y = p.y + r * 0.56 * @sin(a) };
            b.ellipse(tip, r * 0.44, r * 1.7 / count, a, colors[1]);
            b.ellipse(.{ .x = p.x + r * 0.39 * @cos(a), .y = p.y + r * 0.39 * @sin(a) }, r * 0.34, r * 0.70 / count, a, colors[0]);
        }
        b.ellipse(p, r * 0.285, r * 0.285, 0, 0x3a284b);
        for (0..12) |i| {
            const a = @as(f64, @floatFromInt(i)) * std.math.pi / 6;
            const seed = Point{ .x = p.x + r * 0.214 * @cos(a), .y = p.y + r * 0.214 * @sin(a) };
            b.ellipse(seed, r * 0.028, r * 0.028, 0, 0xffdda0);
        }
        b.ellipse(p, r * 0.13, r * 0.13, 0, 0xffc35e);
    }
};

export fn ct_render(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const area = ct.Region.parse(c, c.request()) orelse return c.fail("请检查画面尺寸和采样区域");
    const out = c.buffer(area.byteCount()) orelse return null;
    paint(c, values, .{ .area = area, .pixels = out.bytes });
    return out.value;
}

// Both entry points render the same composition. Only ct_render honors the
// region, while the editor always draws and hit-tests the whole viewport.
fn paint(c: ct.Call, values: Value, sheet: Sheet) void {
    const w = c.number(c.request(), "width");
    const h = c.number(c.request(), "height");
    sheet.sky(w, h);
    const rows = c.get(values, "flowers");
    for (0..c.count(rows)) |i| {
        const row = c.at(rows, i);
        const p = center(c, row, w, h);
        sheet.stem(p, h, c.number(row, "radius") * @min(w, h) / 100, if (p.x < w / 2) 1 else -1);
    }
    for (0..c.count(rows)) |i| {
        const row = c.at(rows, i);
        sheet.flower(c, row, center(c, row, w, h), c.number(row, "radius") * @min(w, h) / 100);
    }
}

// The final flower wins when two centers coincide. Do not publish a handle
// whose center would hit a different object.
const Handles = struct {
    points: [32]Point = undefined,
    count: usize,
    radius: f64,

    fn hitRadius(w: f64, h: f64) f64 {
        return @min(10, 0.04 * @min(w, h));
    }

    fn init(c: ct.Call, rows: Value, keys: Value, w: f64, h: f64) ?Handles {
        var result = Handles{ .count = c.count(keys orelse rows), .radius = hitRadius(w, h) };
        if (result.count > result.points.len) return null;
        for (0..result.count) |i| {
            const row = if (keys != null)
                c.byKey(rows, c.text(c.at(keys, i)) orelse return null)
            else
                c.at(rows, i);
            result.points[i] = center(c, row orelse return null, w, h);
        }
        return result;
    }

    // Constrain order dependencies to handles within reach of the pointer.
    // Reordering a distant row must not invalidate an active drag.
    fn near(c: ct.Call, x: f64, w: f64, h: f64) Value {
        const r = hitRadius(w, h);
        const q = c.object() orelse return null;
        if (!c.putText(q, "field", "x") or
            !c.putNumber(q, "from", (x - r) * 100 / w - 1e-9) or
            !c.putNumber(q, "until", (x + r) * 100 / w + 1e-9)) return null;
        return c.selectKeys("/flowers", q);
    }

    fn hit(self: *const Handles, p: Point) ?usize {
        return Canvas.hitNodes(p, self.points[0..self.count], self.radius);
    }
};

export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    paint(c, values, .{
        .area = .{ .width = @intCast(b.width), .height = @intCast(b.height) },
        .pixels = b.pixels,
    });
    if (c.number(view, "guides") != 0) {
        for ([_]f64{ 1.0 / 3.0, 2.0 / 3.0 }) |t| {
            b.stroke(.{ .x = b.w * t }, .{ .x = b.w * t, .y = b.h }, 0xffffff, 0.40, 1);
            b.stroke(.{ .y = b.h * t }, .{ .x = b.w, .y = b.h * t }, 0xffffff, 0.40, 1);
        }
    }
    const rows = c.get(values, "flowers");
    const handles = Handles.init(c, rows, null, b.w, b.h) orelse return null;
    const targets = b.targets(c) orelse return null;
    for (handles.points[0..handles.count], 0..) |p, i| {
        if (handles.hit(p) != i) continue;
        const row = c.at(rows, i);
        const key = c.slice(c.get(row, "$id")) orelse return null;
        const label = c.text(c.get(row, "name")) orelse return null;
        const picked = c.matches(view, "pick", key);
        const r = handles.radius;
        const rect = Canvas.Rect{ .x = p.x - r, .y = p.y - r, .w = 2 * r, .h = 2 * r };
        b.panel(rect, r, 0xffffff, if (picked) 1 else 0.66, if (picked) 2 else 1);
        if (picked) {
            const s = r + 4;
            b.panel(.{ .x = p.x - s, .y = p.y - s, .w = 2 * s, .h = 2 * s }, s, b.ink.selected, 1, 2);
        }
        var buf: [80]u8 = undefined;
        const path = std.fmt.bufPrintSentinel(&buf, "/flowers/@{s}", .{key}, 0) catch return null;
        if (!targets.add(.{ .key = path.ptr, .action = "drag", .rect = rect, .label = if (label[0] == 0) "花朵" else label })) return null;
    }
    return targets.output();
}

fn position(first: f64, delta: f64, span: f64) f64 {
    if (@abs(delta) < 1e-9) return first;
    return @max(4, @min(96, first + delta * 100 / span));
}

export fn ct_interact(raw: *ct.CT, values: Value, view: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    const p = Canvas.point(c, event);
    const rows = c.get(values, "flowers");
    if (c.matches(event, "phase", "down")) {
        const w = c.number(event, "width") / c.scale();
        const h = c.number(event, "height") / c.scale();
        const keys = Handles.near(c, p.x, w, h) orelse return null;
        const handles = Handles.init(c, rows, keys, w, h) orelse return null;
        const next = c.clone(view) orelse return null;
        c.put(out, "view", next);
        const index = handles.hit(p) orelse {
            if (!c.putText(next, "pick", "")) return null;
            return out;
        };
        const key = c.at(keys, index);
        const row = c.byKey(rows, c.text(key) orelse return null) orelse return null;
        c.put(next, "pick", key);
        const g = c.object() orelse return null;
        c.put(g, "key", key);
        c.put(g, "x", c.get(row, "x"));
        c.put(g, "y", c.get(row, "y"));
        if (!c.putNumber(g, "startX", p.x) or !c.putNumber(g, "startY", p.y) or
            !c.putNumber(g, "w", w) or !c.putNumber(g, "h", h)) return null;
        c.put(out, "gesture", g);
        return out;
    }
    const key = c.text(c.get(gesture, "key")) orelse return out;
    const row = c.byKey(rows, key) orelse return c.fail("花朵已删除，请重新选择");
    const flower = c.clone(row) orelse return null;
    const x = position(c.number(gesture, "x"), p.x - c.number(gesture, "startX"), c.number(gesture, "w"));
    const y = position(c.number(gesture, "y"), p.y - c.number(gesture, "startY"), c.number(gesture, "h"));
    if (!c.putNumber(flower, "x", x) or !c.putNumber(flower, "y", y)) return null;
    const updated = c.clone(rows) orelse return null;
    c.setByKey(updated, key, flower);
    const next = c.clone(values) orelse return null;
    c.put(next, "flowers", updated);
    c.put(out, "values", next);
    return out;
}
