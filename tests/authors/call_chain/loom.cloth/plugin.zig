const ct = @import("cutrans");
const lookup = @import("table").lookup;
const Value = ct.Value;
extern fn loom_mask(raw: *ct.CT, pick: u32) i32;

fn singleShaft(mask: u8) u8 {
    return if (@popCount(mask) == 1) @ctz(mask) else 255;
}

export fn ct_render(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const pick = c.number(values, "pick");
    const sample = c.linked("loom.swatch") orelse return c.fail("缺少 loom.swatch");
    const mask = loom_mask(sample.raw, @intFromFloat(pick));
    if (mask < 0 or mask > 255) return c.fail("读取纹板失败，请检查提综包及其附件");
    const lift = lookup(c, "single-shaft/1", 256, singleShaft, @intCast(mask)) orelse return null;
    if (lift > 7) return c.fail("此纹样每纬必须提起一根综线");
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "pick", pick) or
        !c.putNumber(out, "mask", @floatFromInt(mask)) or
        !c.putNumber(out, "lift", @floatFromInt(lift))) return null;
    return out;
}

const Canvas = ct.Canvas;
const keys = [_]ct.String{ "pick/0", "pick/1", "pick/2", "pick/3", "pick/4", "pick/5", "pick/6", "pick/7" };

fn digit(b: Canvas, n: usize, x: f64, y: f64, r: f64, color: u32) void {
    const bits = [_]u8{ 0x3f, 0x06, 0x5b, 0x4f, 0x66, 0x6d, 0x7d, 0x07 };
    const points = [_]Canvas.Point{
        .{ .x = x - r, .y = y - r * 2 }, .{ .x = x + r, .y = y - r * 2 },
        .{ .x = x + r, .y = y },         .{ .x = x + r, .y = y + r * 2 },
        .{ .x = x - r, .y = y + r * 2 }, .{ .x = x - r, .y = y },
    };
    for (0..7) |i| {
        if (bits[n] & (@as(u8, 1) << @intCast(i)) == 0) continue;
        b.stroke(points[if (i == 6) 5 else i], points[if (i == 6) 2 else (i + 1) % 6], color, 1, r * 0.42);
    }
}

export fn ct_draw(raw: *ct.CT, _: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const row = c.preview() orelse return null;
    const pick: usize = @intFromFloat(c.number(row, "pick"));
    const lift: usize = @intFromFloat(c.number(row, "lift"));
    const b = Canvas.init(c) orelse return null;
    const targets = b.targets(c) orelse return null;
    const w = b.w / 8;
    const r = @min(w * 0.07, b.h * 0.019);
    const labels = c.number(view, "labels") != 0;
    for (0..8) |i| {
        const x = w * @as(f64, @floatFromInt(i));
        const cx = x + w * 0.5;
        const high = i == lift;
        const color = if (high) b.ink.accent else b.ink.muted;
        const y = b.h * @as(f64, if (high) 0.20 else 0.42);
        b.panel(.{ .x = x + w * 0.10, .y = y, .w = w * 0.8, .h = b.h * 0.22 }, r, color, if (high) 0.24 else 0.09, 0);
        for (0..7) |j| {
            const warp = cx + w * (@as(f64, @floatFromInt(j)) - 3) * 0.085;
            b.stroke(.{ .x = warp, .y = b.h * 0.09 }, .{ .x = warp, .y = b.h * 0.71 }, color, 0.6, w * 0.018);
        }
        b.panel(.{ .x = cx - 2.4 * r, .y = y + b.h * 0.11 - 3.4 * r, .w = 4.8 * r, .h = 6.8 * r }, r, color, 1, 0);
        if (labels) digit(b, i, cx, y + b.h * 0.11, r, b.ink.background);
        const button = Canvas.Rect{ .x = x + w * 0.08, .y = b.h * 0.78, .w = w * 0.84, .h = b.h * 0.18 };
        b.panel(button, r, if (pick == i) b.ink.accent else b.ink.line, 1, if (pick == i) 0 else 1);
        if (labels) digit(b, i, cx, b.h * 0.87, r, if (pick == i) b.ink.background else b.ink.text);
        if (!targets.add(.{ .key = keys[i], .action = "choose", .rect = button, .label = "纬线号", .value = c.num(@floatFromInt(i)) })) return null;
    }
    const edge = w * @as(f64, @floatFromInt(lift));
    for (0..4) |j| {
        const y = b.h * (0.334 + @as(f64, @floatFromInt(j)) * 0.012);
        b.stroke(.{ .x = 0, .y = y }, .{ .x = edge, .y = y }, b.ink.trace, 1, b.h * 0.008);
        b.stroke(.{ .x = edge + w, .y = y }, .{ .x = b.w, .y = y }, b.ink.trace, 1, b.h * 0.008);
    }
    return targets.output();
}

export fn ct_interact(raw: *ct.CT, values: Value, _: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    var remembered = gesture;
    if (c.matches(event, "phase", "down")) {
        const y = c.number(event, "y") / c.number(event, "height");
        const at = c.number(event, "x") * 8 / c.number(event, "width");
        if (y < 0.78 or y >= 0.96 or at - @floor(at) < 0.08 or at - @floor(at) >= 0.92) return out;
        remembered = c.object() orelse return null;
        c.put(remembered, "width", c.get(event, "width"));
        c.put(out, "gesture", remembered);
    }
    const width = c.number(remembered, "width");
    if (width <= 0) return out;
    const next = c.clone(values) orelse return null;
    if (!c.putNumber(next, "pick", @min(7, @floor(c.number(event, "x") * 8 / width)))) return null;
    c.put(out, "values", next);
    return out;
}
