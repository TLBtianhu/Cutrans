const ct = @import("cutrans");
const Canvas = ct.Canvas;
const V = ct.Value;
const Point = Canvas.Point;

// A uniform metric scale, east to the right, north up.
const Map = struct {
    region: Canvas.Plot,
    middle: f64,

    fn units(m: Map) f64 {
        return (m.region.b - m.region.a) / m.region.rect.w;
    }

    fn screen(m: Map, east: f64, north: f64) Point {
        return .{
            .x = (east - m.region.a) / m.units(),
            .y = m.region.rect.h / 2 - (north - m.middle) / m.units(),
        };
    }

    fn ground(m: Map, p: Point) Point {
        return .{
            .x = m.region.a + p.x * m.units(),
            .y = m.middle + (m.region.rect.h / 2 - p.y) * m.units(),
        };
    }
};

// A synthetic meander at fixed ground coordinates. The shoreline is a visual guide.
fn channel(b: Canvas, m: Map, outline: bool) void {
    const dark = b.ink.background < 0x808080;
    const woods: u32 = if (dark) 0x253e3b else 0xd9e6d6;
    const sand: u32 = if (dark) 0x776647 else 0xf1dbb4;
    const water: u32 = if (dark) 0x1a637e else 0x87c5d4;
    const contour: u32 = if (dark) 0x36524c else 0xb1c9b8;
    const pixel = m.units() / b.k;
    for (0..b.width) |x| {
        const east = m.region.a + (@as(f64, @floatFromInt(x)) + 0.5) * pixel;
        const u = east - 48;
        const river = 20 + 5.6 * @sin(u * 0.145) + 2.8 * @sin(u * 0.27);
        const width = 3 + 0.95 * @sin(u * 0.24 + 1);
        const terrace = 0.38 * @sin(u * 0.19 + 0.4);
        for (0..b.height) |y| {
            const north = m.middle + (b.h * b.k * 0.5 - @as(f64, @floatFromInt(y)) - 0.5) * pixel;
            const d = @abs(north - river) - width;
            const h = (d + terrace) * 0.25;
            const color: u32 = if (@abs(d) < 1.5 * pixel) 0x31758b else if (d < 0)
                (if (outline) b.ink.background else if (d < -1.2) water else 0x57a1ba)
            else if (d < 0.8 + terrace) sand else if (outline) b.ink.lane else if (pixel < 0.9 and h - @floor(h) < 0.32 * pixel) contour else woods;
            b.pixels[(y * b.width + x) * 4 ..][0..4].* = .{ @truncate(color >> 16), @truncate(color >> 8), @truncate(color), 255 };
        }
    }
}

fn marker(p: Point, radius: f64) Canvas.Rect {
    return .{ .x = p.x - radius, .y = p.y - radius, .w = 2 * radius, .h = 2 * radius };
}

export fn ct_draw(raw: *ct.CT, values: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const bounds = c.get(view, "bounds");
    const left = c.number(bounds, "left");
    const span = c.number(bounds, "span");
    const m = Map{
        .region = .{ .rect = b.bounds(), .a = left, .b = left + span },
        .middle = c.number(bounds, "middle"),
    };
    channel(b, m, ct.equal(c.editor() orelse "", "river.chart/banks"));
    if (c.number(view, "grid") != 0) {
        const step: f64 = if (span <= 32) 2 else if (span <= 128) 10 else 40;
        b.grid(b.bounds(), m.screen(0, 0), step / m.units(), step / m.units());
    }
    const pos = c.get(c.request(), "position");
    if (c.kind(c.get(pos, "east")) == ct.abi.CT_NUMBER and c.kind(c.get(pos, "north")) == ct.abi.CT_NUMBER) {
        const at = m.screen(c.number(pos, "east"), c.number(pos, "north"));
        if (Canvas.hitRect(at, b.bounds())) {
            b.stroke(.{ .x = at.x }, .{ .x = at.x, .y = b.h }, b.ink.text, 0.68, 1);
            b.stroke(.{ .y = at.y }, .{ .x = b.w, .y = at.y }, b.ink.text, 0.68, 1);
            b.panel(marker(at, 15), 15, b.ink.text, 0.94, 1.5);
        }
    }
    const targets = b.targets(c) orelse return null;
    const p = m.screen(c.number(values, "east"), c.number(values, "north"));
    if (Canvas.hitRect(p, b.bounds())) {
        b.panel(marker(p, 10), 10, 0x613321, 1, 0);
        b.panel(marker(p, 8), 8, 0xfff9ed, 1, 0);
        b.panel(marker(p, 5), 5, 0xea532a, 1, 0);
        if (c.matches(view, "tool", "布点") and !targets.add(.{
            .key = "/station", .action = "drag", .label = "移动测站", .rect = marker(p, 11),
        })) return null;
    }
    return targets.withPlot(m.region);
}

export fn ct_interact(raw: *ct.CT, values: V, view: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    const bounds = c.get(view, "bounds");
    const down = c.matches(event, "phase", "down");
    const m = Map{
        .region = Canvas.Plot.read(c, event) orelse return reply,
        .middle = c.number(if (down) bounds else gesture, "middle"),
    };
    const p = Canvas.point(c, event);
    const ground = m.ground(p);
    if (down) {
        const g = c.object() orelse return null;
        const east = c.number(values, "east");
        const north = c.number(values, "north");
        const center = m.screen(east, north);
        const pan = c.matches(view, "tool", "平移");
        const station = !pan and Canvas.hitRect(center, m.region.rect) and Canvas.hitRect(p, marker(center, 11));
        if (!c.putNumber(g, "middle", m.middle) or !c.putBool(g, "station", station) or
            !c.putNumber(g, "x", p.x) or !c.putNumber(g, "y", p.y) or
            !c.putNumber(g, "east", east) or !c.putNumber(g, "north", north)) return null;
        c.put(reply, "gesture", g);
    } else {
        const dx = (p.x - c.number(gesture, "x")) * m.units();
        const dy = (c.number(gesture, "y") - p.y) * m.units();
        if (c.matches(view, "tool", "平移")) {
            const next = c.clone(view) orelse return null;
            const window = c.clone(bounds) orelse return null;
            if (!c.putNumber(window, "left", @min(10000, @max(-10000, m.region.a - dx))) or
                !c.putNumber(window, "middle", @min(10000, @max(-10000, m.middle - dy)))) return null;
            c.put(next, "bounds", window);
            c.put(reply, "view", next);
        } else if (c.number(gesture, "station") != 0) {
            const next = c.clone(values) orelse return null;
            if (!c.putNumber(next, "east", c.number(gesture, "east") + dx) or
                !c.putNumber(next, "north", c.number(gesture, "north") + dy)) return null;
            c.put(reply, "values", next);
        } else if (c.matches(event, "phase", "up")) {
            const cursor = c.object() orelse return null;
            if (!c.putNumber(cursor, "east", ground.x) or !c.putNumber(cursor, "north", ground.y)) return null;
            c.put(reply, "position", cursor);
        }
    }
    return reply;
}
