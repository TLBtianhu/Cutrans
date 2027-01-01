const ct = @import("cutrans");
const V = ct.Value;
const Canvas = ct.Canvas;
const Point = Canvas.Point;
const tolerance = 1e-12;

fn sq(x: f64) f64 {
    return x * x;
}
fn clamp(x: f64) f64 {
    return @min(1, @max(-1, x));
}

const Reading = struct {
    east: f64,
    north: f64,

    fn parse(c: ct.Call, obj: V) ?Reading {
        if (c.kind(c.get(obj, "east")) != ct.abi.CT_NUMBER or
            c.kind(c.get(obj, "north")) != ct.abi.CT_NUMBER) return null;
        const x = c.number(obj, "east");
        const y = c.number(obj, "north");
        if (@abs(x) > 1 or @abs(y) > 1) return null;
        return .{ .east = x, .north = y };
    }

    fn value(p: Reading, c: ct.Call) V {
        const obj = c.object() orelse return null;
        if (!c.putNumber(obj, "east", p.east) or !c.putNumber(obj, "north", p.north)) return null;
        return obj;
    }

    fn left(p: Reading) f64 {
        return 0.75 + 0.5 * p.east;
    }
    fn right(p: Reading) f64 {
        return 0.75 + 0.5 * p.north;
    }
};

const Side = enum {
    north,
    south,
    tangent,

    fn label(s: Side) ct.String {
        return switch (s) {
            .north => "北侧交点",
            .south => "南侧交点",
            .tangent => "两圆相切，确认基线上的点",
        };
    }
};

const Baseline = enum {
    short,
    long,

    fn half(b: Baseline) f64 {
        return if (b == .short) 0.45 else 0.6;
    }

    // Sounders lie at (-a,0) and (+a,0). Subtract the two circle equations.
    fn solve(b: Baseline, p: Reading, s: Side) ?Reading {
        const a = b.half();
        const x = (sq(p.left()) - sq(p.right())) / (4 * a);
        const y2 = sq(p.left()) - sq(x + a);
        if (y2 < -tolerance or y2 > 1 + tolerance or @abs(x) > 1 + tolerance) return null;
        if ((y2 <= tolerance) != (s == .tangent)) return null;
        const y = if (s == .tangent) 0 else @sqrt(@min(y2, 1));
        return .{ .east = clamp(x), .north = if (s == .south) -y else y };
    }

    fn inverse(b: Baseline, p: Reading, s: Side) ?Reading {
        const a = b.half();
        const x = 2 * (@sqrt(sq(p.east + a) + sq(p.north)) - 0.75);
        const y = 2 * (@sqrt(sq(p.east - a) + sq(p.north)) - 0.75);
        if (@abs(x) > 1 + tolerance or @abs(y) > 1 + tolerance) return null;
        const q = Reading{ .east = clamp(x), .north = clamp(y) };
        // Re-apply the same degeneracy rule and never switch to the opposite side.
        const check = b.solve(q, s) orelse return null;
        if ((p.north > 0) != (check.north > 0) or (p.north < 0) != (check.north < 0)) return null;
        return q;
    }
};

export fn ct_locate(raw: *ct.CT, _: V) V {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    const hits = c.array() orelse return null;
    const p = Reading.parse(c, c.get(q, "position")) orelse return hits;
    const b: Baseline = if (c.matches(q, "path", "/short")) .short else if (c.matches(q, "path", "/long")) .long else return hits;
    const reverse = c.number(q, "reverse") != 0;
    for ([_]Side{ .north, .south, .tangent }) |s| {
        if (c.get(q, "branch") != null and !c.matches(q, "branch", @tagName(s))) continue;
        const to = (if (reverse) b.inverse(p, s) else b.solve(p, s)) orelse continue;
        const hit = c.locationHit(to.value(c) orelse return null) orelse return null;
        if (!c.putText(hit, "branch", @tagName(s)) or !c.putText(hit, "label", s.label())) return null;
        if (!reverse and s == .tangent and !c.putBool(hit, "confirm", true)) return null;
        c.append(hits, hit);
    }
    return hits;
}

// One query follows exactly one ray. The result contains only signal strength.
export fn ct_render(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    const p = Reading.parse(c, q) orelse return c.fail("测距值超出方格");
    const route = c.text(c.get(q, "trace")) orelse return null;
    var signal = c.number(values, "gain");
    if (route[0] == 0) {
        signal /= 1 + sq(p.east - 0.25) + sq(p.north - 0.4);
    } else {
        const b: Baseline = switch (route[0]) {
            'A', 'a', '1' => .short,
            'B', 'b', '2' => .long,
            else => return c.fail("测距路线只接受 A、a、1、B、b、2"),
        };
        const s: Side = switch (route[0]) {
            'A', 'B' => .north,
            'a', 'b' => .south,
            else => .tangent,
        };
        const id: u64 = @intFromFloat(c.number(values, @tagName(b)));
        if (id == 0) return c.fail("这条基线没有接入来源");
        const next = b.solve(p, s) orelse return c.fail("这条测距路线没有交点");
        const query = next.value(c) orelse return null;
        if (!c.putText(query, "trace", route + 1)) return null;
        const sample = c.read(id, query) orelse return null;
        signal *= c.number(sample, "echo");
    }
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "echo", signal)) return null;
    return out;
}

const Chart = struct {
    x: f64,
    y: f64,
    radius: f64,

    fn layout(w: f64, h: f64) Chart {
        const r = @min(w / 3.8, h / 2.32);
        return .{ .x = w / 2 - 0.65 * r, .y = h / 2, .radius = r };
    }

    fn point(m: Chart, x: f64, y: f64) Point {
        return .{ .x = m.x + x * m.radius, .y = m.y - y * m.radius };
    }

    fn rect(m: Chart) Canvas.Rect {
        return .{ .x = m.x - m.radius, .y = m.y - m.radius, .w = 2 * m.radius, .h = 2 * m.radius };
    }

    fn ring(m: Chart, b: *const Canvas, center: f64, radius: f64, col: u32) void {
        const first = m.point(center + radius, 0);
        var last = first;
        for (1..129) |i| {
            const angle = @as(f64, @floatFromInt(i)) * 6.283185307179586 / 128;
            const p = m.point(center + radius * @cos(angle), radius * @sin(angle));
            b.stroke(last, p, col, 0.8, 1.35);
            last = p;
        }
    }

    fn mini(main: Chart, b: *const Canvas, base: Baseline, reading: ?Reading, connected: bool) void {
        const offset: f64 = if (base == .short) -0.54 else 0.54;
        const m = Chart{ .x = main.x + 1.72 * main.radius, .y = main.y + offset * main.radius, .radius = main.radius * 0.29 };
        const a = base.half();
        b.panel(m.rect(), 0, b.ink.lane, 1, 0);
        b.panel(m.rect(), 0, b.ink.major, 0.6, 1);
        const start = m.point(-a, 0);
        const end = m.point(a, 0);
        b.stroke(start, end, b.ink.major, 1, 1);
        const c1 = if (connected) b.ink.info else b.ink.disabled;
        const c2 = if (connected) b.ink.accent else b.ink.disabled;
        dot(b, start, 3, c1, 0);
        dot(b, end, 3, c2, 0);
        // A / B identify the two paths even when both have the same source.
        const x = m.x - 1.65 * m.radius;
        const y = m.y - 1.4 * m.radius;
        if (base == .short) {
            b.curve(&.{ .{ .x = x - 4, .y = y + 5 }, .{ .x = x, .y = y - 5 }, .{ .x = x + 4, .y = y + 5 } }, b.ink.muted, 1.6);
            b.stroke(.{ .x = x - 2, .y = y + 1 }, .{ .x = x + 2, .y = y + 1 }, b.ink.muted, 1, 1.5);
        } else {
            b.panel(.{ .x = x - 3, .y = y - 5, .w = 6, .h = 5 }, 2, b.ink.muted, 1, 1.5);
            b.panel(.{ .x = x - 3, .y = y, .w = 7, .h = 5 }, 2, b.ink.muted, 1, 1.5);
            b.stroke(.{ .x = x - 3, .y = y - 5 }, .{ .x = x - 3, .y = y + 5 }, b.ink.muted, 1, 1.5);
        }
        const p = reading orelse return;
        if (!connected) return;
        m.ring(b, -a, p.left(), c1);
        m.ring(b, a, p.right(), c2);
        var solved = false;
        for ([_]Side{ .north, .south, .tangent }) |s| {
            const q = base.solve(p, s) orelse continue;
            solved = true;
            const hit = m.point(q.east, q.north);
            dot(b, hit, 5, b.ink.lane, 0);
            dot(b, hit, 3.5, b.ink.selected, 0);
        }
        if (!solved) {
            b.stroke(m.point(-0.1, -0.1), m.point(0.1, 0.1), b.ink.@"error", 1, 2);
            b.stroke(m.point(-0.1, 0.1), m.point(0.1, -0.1), b.ink.@"error", 1, 2);
        }
    }
};

fn dot(b: *const Canvas, p: Point, r: f64, col: u32, stroke: f64) void {
    b.panel(.{ .x = p.x - r, .y = p.y - r, .w = 2 * r, .h = 2 * r }, r, col, 1, stroke);
}

export fn ct_draw(raw: *ct.CT, values: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const m = Chart.layout(b.w, b.h);
    const p = Reading.parse(c, c.get(c.request(), "position"));
    b.panel(m.rect(), 0, b.ink.lane, 1, 0);
    if (c.number(view, "grid") != 0) {
        for (0..17) |i| {
            const u = @as(f64, @floatFromInt(i)) / 8 - 1;
            const color = if (i % 4 == 0) b.ink.major else b.ink.line;
            b.stroke(m.point(u, -1), m.point(u, 1), color, 0.5, 1);
            b.stroke(m.point(-1, u), m.point(1, u), color, 0.5, 1);
        }
    }
    b.panel(m.rect(), 0, b.ink.major, 1, 1);
    b.stroke(m.point(-1, 0), m.point(1, 0), b.ink.info, 0.8, 1);
    b.stroke(m.point(0, -1), m.point(0, 1), b.ink.accent, 0.8, 1);
    b.curve(&.{ m.point(-0.03, 1.04), m.point(0, 1.1), m.point(0.03, 1.04) }, b.ink.accent, 2);
    b.curve(&.{ m.point(1.04, -0.03), m.point(1.1, 0), m.point(1.04, 0.03) }, b.ink.info, 2);
    if (p) |q| {
        const at = m.point(q.east, q.north);
        b.stroke(m.point(q.east, -1), at, b.ink.info, 1, 1.5);
        b.stroke(m.point(-1, q.north), at, b.ink.accent, 1, 1.5);
        dot(&b, at, 10, b.ink.selected, 1.5);
        dot(&b, at, 5, b.ink.selected, 0);
    } else {
        dot(&b, m.point(0, 0), 10, b.ink.muted, 1);
    }
    if (m.radius >= 30) {
        m.mini(&b, .short, p, c.number(values, "short") != 0);
        m.mini(&b, .long, p, c.number(values, "long") != 0);
    }
    const targets = b.targets(c) orelse return null;
    if (!targets.add(.{ .key = "/chart", .action = "locate", .rect = m.rect(), .label = "设置两站测距" })) return null;
    return targets.output();
}

export fn ct_interact(raw: *ct.CT, _: V, _: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    const pt = Canvas.point(c, event);
    const m = Chart.layout(c.number(event, "width") / c.scale(), c.number(event, "height") / c.scale());
    if (c.matches(event, "phase", "down") and Canvas.hitRect(pt, m.rect())) {
        const g = c.object() orelse return null;
        if (!c.putBool(g, "active", true)) return null;
        c.put(reply, "gesture", g);
    }
    if (c.matches(event, "phase", "up") and c.number(gesture, "active") != 0) {
        const reading = Reading{ .east = clamp((pt.x - m.x) / m.radius), .north = clamp((m.y - pt.y) / m.radius) };
        c.put(reply, "position", reading.value(c) orelse return null);
    }
    return reply;
}
