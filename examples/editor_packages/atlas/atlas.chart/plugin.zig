const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Point = Canvas.Point;
const Value = ct.Value;

const Camera = struct {
    center: Point,
    origin: Point,
    step: f64,

    fn from(c: ct.Call, view: Value, w: f64, h: f64) Camera {
        const camera = c.get(view, "camera");
        return .{
            .center = coords(c, camera),
            .origin = .{ .x = w / 2, .y = h / 2 },
            .step = @min(w / 100, h / 60) * c.number(camera, "zoom"),
        };
    }

    fn map(self: Camera, p: Point) Point {
        return .{
            .x = self.origin.x + (p.x - self.center.x) * self.step,
            .y = self.origin.y + (p.y - self.center.y) * self.step,
        };
    }
};

fn coords(c: ct.Call, obj: Value) Point {
    return .{ .x = c.number(obj, "x"), .y = c.number(obj, "y") };
}

fn cross(b: Canvas, p: Point, size: f64, rgb: u32, width: f64) void {
    b.stroke(.{ .x = p.x - size, .y = p.y }, .{ .x = p.x + size, .y = p.y }, rgb, 1, width);
    b.stroke(.{ .x = p.x, .y = p.y - size }, .{ .x = p.x, .y = p.y + size }, rgb, 1, width);
}

fn disc(b: Canvas, p: Point, r: f64, rgb: u32, opacity: f64) void {
    b.panel(.{ .x = p.x - r, .y = p.y - r, .w = 2 * r, .h = 2 * r }, r, rgb, opacity, 0);
}

// 所有星点都按屏幕距离拾取。中心重合时取最后绘制的一颗。
const Sky = struct {
    points: [128]Point = undefined,
    count: usize,

    fn project(c: ct.Call, stars: Value, cam: Camera) ?Sky {
        var sky = Sky{ .count = c.count(stars) };
        if (sky.count > sky.points.len) return null;
        for (sky.points[0..sky.count], 0..) |*p, i| {
            p.* = cam.map(coords(c, c.at(stars, i) orelse return null));
        }
        return sky;
    }

    fn pick(self: *const Sky, p: Point) ?usize {
        return Canvas.hitNodes(p, self.points[0..self.count], 12);
    }
};

export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const t = b.targets(c) orelse return null;
    const cam = Camera.from(c, view, b.w, b.h);
    const stars = c.get(values, "stars") orelse return null;
    const sky = Sky.project(c, stars, cam) orelse return null;
    const dark = ct.equal(c.text(c.appearance()) orelse "light", "dark");
    const ink: u32 = if (dark) 0x91e8ff else 0x195076;
    const accent: u32 = if (dark) 0xffc568 else 0xb64717;
    const paper: u32 = if (dark) 0x0b1b31 else 0xf4f5ea;
    b.panel(b.bounds(), 0, paper, 1, 0);
    // 十个图上单位一格。边界不随缩放改变。
    for (0..11) |i| {
        const d: f64 = @floatFromInt(i * 10);
        b.stroke(cam.map(.{ .x = d }), cam.map(.{ .x = d, .y = 60 }), ink, 0.15, 0.7);
        if (i <= 6) b.stroke(cam.map(.{ .y = d }), cam.map(.{ .x = 100, .y = d }), ink, 0.15, 0.7);
    }
    for (0..11) |i| {
        for (0..7) |j| {
            disc(b, cam.map(.{ .x = @floatFromInt(i * 10), .y = @floatFromInt(j * 10) }), 1.3, ink, 0.45);
        }
    }
    if (c.number(view, "lines") != 0) {
        for (sky.points[0..sky.count], 0..) |p, i| {
            if (i > 0) b.stroke(sky.points[i - 1], p, ink, 0.65, 1.5);
        }
    }
    // 十字标记来自计算包，随作品改动，和选中的星分开显示。
    const center = c.preview() orelse return null;
    if (c.number(center, "flux") > 0) cross(b, cam.map(coords(c, center)), 8, accent, 2);
    for (sky.points[0..sky.count], 0..) |p, i| {
        const star = c.at(stars, i) orelse return null;
        const key = c.get(star, "$id");
        const selected = c.matches(view, "star", c.slice(key) orelse return null);
        const radius = 2 + c.number(star, "flux") * 0.55;
        const color = if (selected) accent else ink;
        disc(b, p, radius + 9, color, 0.10);
        disc(b, p, radius + 4, color, 0.22);
        disc(b, p, radius, color, 1);
        if (selected) {
            const r = radius + 13;
            b.panel(.{ .x = p.x - r, .y = p.y - r, .w = r * 2, .h = r * 2 }, r, accent, 1, 2);
            cross(b, p, radius * 0.6, paper, 1.5);
        }
        if (c.matches(view, "tool", "pan")) continue;
        // 保证目标中心就是可见星心。压到边缘时缩小登记区域。
        const r = @min(10, p.x, p.y, b.w - p.x, b.h - p.y);
        if (r <= 0 or sky.pick(p) != i) continue;
        const name = c.text(c.get(star, "name")) orelse return null;
        if (!t.add(.{
            .key = c.text(key) orelse return null,
            .action = if (c.matches(view, "tool", "move")) "move" else "select",
            .label = if (name[0] != 0) name else null,
            .rect = .{ .x = p.x - r, .y = p.y - r, .w = 2 * r, .h = 2 * r },
            .value = c.get(star, "flux"),
        })) return null;
    }
    return t.output();
}

export fn ct_interact(raw: *ct.CT, values: Value, view: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const p = Canvas.point(c, event);
    const stars = c.get(values, "stars") orelse return null;
    const reply = c.object() orelse return null;
    if (c.matches(event, "phase", "down")) {
        const cam = Camera.from(c, view, c.number(event, "width") / c.scale(), c.number(event, "height") / c.scale());
        const g = c.object() orelse return null;
        var start = c.get(view, "camera");
        if (!c.matches(view, "tool", "pan")) {
            const sky = Sky.project(c, stars, cam) orelse return null;
            const i = sky.pick(p) orelse return reply;
            start = c.at(stars, i) orelse return null;
            const key = c.get(start, "$id") orelse return null;
            const next = c.clone(view) orelse return null;
            c.put(next, "star", key);
            c.put(reply, "view", next);
            if (c.matches(view, "tool", "select")) return reply;
            c.put(g, "key", key);
        }
        if (!c.putNumber(g, "downX", p.x) or !c.putNumber(g, "downY", p.y) or
            !c.putNumber(g, "step", cam.step)) return null;
        c.put(g, "x", c.get(start, "x") orelse return null);
        c.put(g, "y", c.get(start, "y") orelse return null);
        c.put(reply, "gesture", g);
        return reply;
    }
    const step = c.number(gesture, "step");
    if (step <= 0) return reply;
    const key = c.text(c.get(gesture, "key"));
    const sign: f64 = if (key == null) -1 else 1;
    const x = c.number(gesture, "x") + sign * (p.x - c.number(gesture, "downX")) / step;
    const y = c.number(gesture, "y") + sign * (p.y - c.number(gesture, "downY")) / step;
    const src = if (key) |id| c.byKey(stars, id) else c.get(view, "camera");
    const dst = c.clone(src orelse return c.fail("星点已经移除")) orelse return null;
    if (!c.putNumber(dst, "x", @max(0, @min(100, x))) or
        !c.putNumber(dst, "y", @max(0, @min(60, y)))) return null;
    if (key) |id| {
        const next = c.clone(values) orelse return null;
        const rows = c.clone(stars) orelse return null;
        c.setByKey(rows, id, dst);
        c.put(next, "stars", rows);
        c.put(reply, "values", next);
    } else {
        const next = c.clone(view) orelse return null;
        c.put(next, "camera", dst);
        c.put(reply, "view", next);
    }
    return reply;
}
