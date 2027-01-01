const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Point = Canvas.Point;
const Value = ct.Value;

fn bounds(c: ct.Call, view: Value, w: f64, h: f64) Canvas.Rect {
    const lens = c.get(view, "lens");
    const size = @min(w, h) * 0.90 * c.number(lens, "zoom");
    return .{
        .x = w / 2 - size * c.number(lens, "cx"),
        .y = h / 2 - size * c.number(lens, "cy"),
        .w = size,
        .h = size,
    };
}

fn onSheet(c: ct.Call, r: Canvas.Rect, p: Value) Point {
    return .{ .x = r.x + r.w * c.number(p, "x"), .y = r.y + r.h * c.number(p, "y") };
}

fn dot(b: *const Canvas, p: Point, radius: f64, color: u32, border: f64) void {
    b.panel(.{ .x = p.x - radius, .y = p.y - radius, .w = 2 * radius, .h = 2 * radius }, radius, color, 1, border);
}

fn rosette(b: *const Canvas, p: Point, radius: f64, ink: u32) void {
    if (p.x < -radius or p.y < -radius or p.x > b.w + radius or p.y > b.h + radius) return;
    var x = radius;
    var y: f64 = 0;
    // 以 30° 为步长画十二瓣。
    for (0..12) |i| {
        const petal = if (i % 2 == 0) @as(f64, 1) else 0.78;
        const end = Point{ .x = p.x + x * petal, .y = p.y + y * petal };
        b.stroke(p, end, 0xfff3da, 1, radius * 0.25);
        dot(b, end, radius * 0.1, 0xf8b955, 0);
        const nx = 0.8660254037844386 * x - 0.5 * y;
        y = 0.5 * x + 0.8660254037844386 * y;
        x = nx;
    }
    dot(b, p, radius * 0.45, ink, 0);
    dot(b, p, radius * 0.32, 0xfff3da, 1.5);
    dot(b, p, radius * 0.16, 0xf8b955, 0);
}

export fn ct_draw(raw: *ct.CT, _: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const marks = c.get(c.preview() orelse return null, "marks");
    const r = bounds(c, view, b.w, b.h);
    const ink: u32 = if (c.matches(view, "ink", "蓝晒")) 0x164879 else 0x992f26;
    b.panel(r, 2, ink, 1, 0);
    const pad = 0.026 * r.w;
    b.panel(.{ .x = r.x + pad, .y = r.y + pad, .w = r.w - 2 * pad, .h = r.h - 2 * pad }, 1, 0xfff3da, 0.8, 1);
    if (c.number(view, "grid") != 0) {
        for (1..8) |i| {
            const d = r.w * @as(f64, @floatFromInt(i)) / 8;
            const alpha: f64 = if (i == 4) 0.65 else 0.20;
            b.stroke(.{ .x = r.x + d, .y = r.y }, .{ .x = r.x + d, .y = r.y + r.h }, 0xfff3da, alpha, 1);
            b.stroke(.{ .x = r.x, .y = r.y + d }, .{ .x = r.x + r.w, .y = r.y + d }, 0xfff3da, alpha, 1);
        }
    }
    const radius = r.w * @min(0.095, 0.14 / @sqrt(@as(f64, @floatFromInt(c.count(marks)))));
    for (0..c.count(marks)) |i| {
        rosette(&b, onSheet(c, r, c.at(marks, i)), radius, ink);
    }
    const pos = c.get(c.request(), "position");
    if (c.kind(c.get(pos, "x")) == ct.abi.CT_NUMBER and c.kind(c.get(pos, "y")) == ct.abi.CT_NUMBER and
        c.number(pos, "x") >= 0 and c.number(pos, "x") <= 1 and c.number(pos, "y") >= 0 and c.number(pos, "y") <= 1)
    {
        const center = onSheet(c, r, pos);
        dot(&b, center, 12, 0x0f192d, 4);
        dot(&b, center, 11, 0x64ffdd, 2);
        dot(&b, center, 2, 0x64ffdd, 0);
    }
    const t = b.targets(c) orelse return null;
    if (!t.add(.{ .key = "/paper", .action = "point", .label = "定位", .rect = r })) return null;
    return t.output();
}

export fn ct_interact(raw: *ct.CT, _: Value, view: Value, event: Value, _: Value) Value {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    if (!c.matches(event, "phase", "up")) return reply;
    const r = bounds(c, view, c.number(event, "width") / c.scale(), c.number(event, "height") / c.scale());
    const p = Canvas.point(c, event);
    if (!Canvas.hitRect(p, r)) return reply;
    const pos = c.object() orelse return null;
    if (!c.putNumber(pos, "x", (p.x - r.x) / r.w) or !c.putNumber(pos, "y", (p.y - r.y) / r.h)) return null;
    c.put(reply, "position", pos);
    return reply;
}
