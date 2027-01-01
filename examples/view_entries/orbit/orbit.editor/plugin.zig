const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Value = ct.Value;
const Vec = @Vector(3, f64);
const radians = 3.141592653589793 / 180.0;
const max_bodies = 24;

fn dot(v: Vec, w: Vec) f64 {
    return @reduce(.Add, v * w);
}

fn times(v: Vec, s: f64) Vec {
    return v * @as(Vec, @splat(s));
}

fn coordinate(c: ct.Call, row: Value) Vec {
    return .{ c.number(row, "x"), c.number(row, "y"), c.number(row, "z") };
}

const Camera = struct {
    frame: Canvas.Rect,
    right: Vec,
    up: Vec,
    back: Vec,
    focal: f64,
    const distance = 8;

    fn read(c: ct.Call, view: Value, rect: Canvas.Rect) Camera {
        const yaw = radians * c.number(view, "azimuth");
        const pitch = radians * c.number(view, "elevation");
        return .{
            .frame = rect,
            .right = .{ @cos(yaw), 0, -@sin(yaw) },
            .up = .{ -@sin(pitch) * @sin(yaw), @cos(pitch), -@sin(pitch) * @cos(yaw) },
            .back = .{ @cos(pitch) * @sin(yaw), @sin(pitch), @cos(pitch) * @cos(yaw) },
            .focal = @min(rect.w, rect.h) * 1.48 * c.number(view, "zoom"),
        };
    }

    // Positive Z in camera space points away from the viewer.
    fn cameraSpace(self: Camera, p: Vec) Vec {
        return .{ dot(self.right, p), dot(self.up, p), distance - dot(self.back, p) };
    }

    fn ray(self: Camera, x: f64, y: f64) Vec {
        const f = self.frame;
        const v: Vec = .{ (x - f.x - f.w / 2) / self.focal, (f.y + f.h / 2 - y) / self.focal, 1 };
        return times(v, 1 / @sqrt(dot(v, v)));
    }
};

const Span = struct {
    x: usize = 0,
    y: usize = 0,
    width: usize = 0,
};

const Body = struct {
    row: Value,
    center: Vec,
    radius: f64,
    quadratic: f64,
    albedo: Vec,
    selected: bool,
    span: Span = .{},
};

const Intersection = struct {
    index: usize,
    depth: f64,
    facing: f64,
};

const Scene = struct {
    bodies: [max_bodies]Body = undefined,
    count: usize,

    fn load(c: ct.Call, values: Value, view: Value, camera: Camera) ?Scene {
        const rows = c.get(values, "bodies");
        var scene = Scene{ .count = c.count(rows) };
        if (scene.count > max_bodies) return null;
        for (0..scene.count) |i| {
            const row = c.at(rows, i) orelse return null;
            const center = camera.cameraSpace(coordinate(c, row));
            const radius = c.number(row, "radius");
            const key = c.slice(c.get(row, "$id")) orelse return null;
            scene.bodies[i] = .{
                .row = row,
                .center = center,
                .radius = radius,
                .quadratic = dot(center, center) - radius * radius,
                .albedo = if (c.matches(row, "tint", "铜红")) .{ 255, 112, 67 } else if (c.matches(row, "tint", "碧蓝")) .{ 61, 161, 246 } else if (c.matches(row, "tint", "金黄")) .{ 253, 196, 89 } else .{ 100, 222, 187 },
                .selected = c.matches(view, "selected", key),
            };
        }
        return scene;
    }

    // Both drawing and picking solve |t*d - center|² = radius².
    fn closest(self: *const Scene, d: Vec) ?Intersection {
        var hit: ?Intersection = null;
        for (self.bodies[0..self.count], 0..) |*body, i| {
            const b = dot(d, body.center);
            const determinant = b * b - body.quadratic;
            if (b <= 0 or determinant < 0) continue;
            const root = @sqrt(determinant);
            const t = b - root;
            if (t > 0 and (hit == null or t < hit.?.depth))
                hit = .{ .index = i, .depth = t, .facing = root / body.radius };
        }
        return hit;
    }
};

fn square(a: f64) f64 {
    return a * a;
}

fn shade(body: *const Body, hit: Intersection, d: Vec) Vec {
    const normal = times(times(d, hit.depth) - body.center, 1 / body.radius);
    const light: Vec = .{ -0.48, 0.72, -0.5 };
    const diffuse = @max(0, dot(normal, light));
    const h = light - d;
    const glint = square(square(square(square(square(@max(0, dot(normal, h) / @sqrt(dot(h, h))))))));
    const rim = square(1 - hit.facing);
    const edge: Vec = if (body.selected) .{ 255, 244, 189 } else .{ 95, 145, 222 };
    if (body.selected and hit.facing < 0.19) return edge;
    return times(body.albedo, 0.22 + 0.88 * diffuse) + times(edge, rim * 0.62) + times(.{ 255, 244, 221 }, glint * 0.64);
}

fn backdrop(x: usize, y: usize, h: usize) Vec {
    const t = @as(f64, @floatFromInt(y)) / @as(f64, @floatFromInt(h));
    const hash = (x *% 1597334677) ^ (y *% 3812015801);
    const star: f64 = if ((hash ^ (hash >> 11)) & 2047 == 0) 0.7 else 0;
    return @as(Vec, .{ 10, 15, 30 }) + times(.{ 18, 24, 35 }, 1 - t) + times(.{ 180, 204, 224 }, star);
}

export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const plot = Canvas.Plot{ .rect = b.bounds(), .mapping = .pick };
    const camera = Camera.read(c, view, plot.rect);
    var scene = Scene.load(c, values, view, camera) orelse return c.fail("星体列表超出范围");
    for (0..b.height) |y| {
        var prev: usize = max_bodies;
        var start: usize = 0;
        for (0..b.width) |x| {
            const d = camera.ray((@as(f64, @floatFromInt(x)) + 0.5) / b.k, (@as(f64, @floatFromInt(y)) + 0.5) / b.k);
            var color = backdrop(x, y, b.height);
            if (scene.closest(d)) |hit| {
                const body = &scene.bodies[hit.index];
                color = shade(body, hit, d);
                if (prev != hit.index) start = x;
                prev = hit.index;
                const width = x - start + 1;
                if (width > body.span.width) body.span = .{ .x = start, .y = y, .width = width };
            } else prev = max_bodies;
            const offset = 4 * (y * b.width + x);
            inline for (0..3) |k| b.pixels[offset + k] = @intFromFloat(@min(255, @max(0, color[k])));
            b.pixels[offset + 3] = 255;
        }
    }

    // Use a pixel inside the longest unobstructed run. A sphere's center
    // may itself be hidden. Fully occluded spheres publish no target.
    const targets = b.targets(c) orelse return null;
    for (scene.bodies[0..scene.count]) |*body| {
        const s = body.span;
        if (s.width == 0) continue;
        const key = c.text(c.get(body.row, "$id")) orelse return null;
        const center = s.x + s.width / 2;
        const r: Canvas.Rect = .{
            .x = @as(f64, @floatFromInt(center)) / b.k,
            .y = @as(f64, @floatFromInt(s.y)) / b.k,
            .w = 1 / b.k,
            .h = 1 / b.k,
        };
        if (!targets.add(.{ .key = key, .action = "pick", .rect = r })) return null;
    }
    return targets.withPlot(plot);
}

export fn ct_interact(raw: *ct.CT, values: Value, view: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    const plot = Canvas.Plot.read(c, event) orelse return c.fail("缺少按下帧的绘图区");
    if (plot.mapping != .pick) return c.fail("需要拾取图");
    const p = Canvas.point(c, event);
    const next = c.clone(view) orelse return null;
    const camera = Camera.read(c, view, plot.rect);
    if (c.matches(event, "phase", "down")) {
        const memory = c.object() orelse return null;
        if (!c.putNumber(memory, "x", p.x) or !c.putNumber(memory, "y", p.y)) return null;
        const scene = Scene.load(c, values, view, camera) orelse return c.fail("星体列表超出范围");
        if (scene.closest(camera.ray(p.x, p.y))) |hit| {
            const row = scene.bodies[hit.index].row;
            c.put(next, "selected", c.get(row, "$id"));
            c.put(memory, "origin", row);
        } else {
            c.put(memory, "yaw", c.get(view, "azimuth"));
            c.put(memory, "pitch", c.get(view, "elevation"));
        }
        c.put(reply, "gesture", memory);
        c.put(reply, "view", next);
        return reply;
    }
    const dx = p.x - c.number(gesture, "x");
    const dy = p.y - c.number(gesture, "y");
    if (c.get(gesture, "origin")) |origin| {
        const id = c.text(c.get(origin, "$id")) orelse return null;
        const rows = c.get(values, "bodies");
        const row = c.clone(c.byKey(rows, id) orelse return c.fail("选中星体已不存在")) orelse return null;
        const start = coordinate(c, origin);
        const per_point = camera.cameraSpace(start)[2] / camera.focal;
        const delta = times(times(camera.right, dx) - times(camera.up, dy), per_point);
        const pos = start + delta;
        inline for (.{ "x", "y", "z" }, 0..) |key, i| {
            const n = if (@abs(delta[i]) < 1e-14) start[i] else @max(-3, @min(3, pos[i]));
            if (n != c.number(row, key) and !c.putNumber(row, key, n)) return null;
        }
        const changed = c.clone(rows) orelse return null;
        c.setByKey(changed, id, row);
        const result = c.clone(values) orelse return null;
        c.put(result, "bodies", changed);
        c.put(reply, "values", result);
    } else {
        const yaw = c.number(gesture, "yaw") + dx * 360 / plot.rect.w;
        const pitch = c.number(gesture, "pitch") + dy * 180 / plot.rect.h;
        const wrapped = if (yaw > 180) yaw - 360 else if (yaw < -180) yaw + 360 else yaw;
        if (!c.putNumber(next, "azimuth", wrapped) or !c.putNumber(next, "elevation", @max(-85, @min(85, pitch)))) return null;
        c.put(reply, "view", next);
    }
    return reply;
}
