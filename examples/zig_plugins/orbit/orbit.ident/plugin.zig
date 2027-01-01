const ct = @import("cutrans");
const Canvas = ct.Canvas;
const std = @import("std");
const Color = @Vector(3, f32);

fn blend(a: Color, b: Color, t: f32) Color {
    return a + (b - a) * @as(Color, @splat(@max(0, @min(t, 1))));
}

fn geometry(c: ct.Call, values: ct.Value, w: f64, h: f64) Canvas.Rect {
    const r = @min(w, h) * c.number(values, "size") * 0.70;
    return .{ .x = c.number(values, "x") * w - r, .y = c.number(values, "y") * h - r, .w = r * 2, .h = r * 2 };
}

// Planet with a tilted, elliptical ring. Distances below are in planet radii.
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const pixels = c.buffer(w * h * 4) orelse return null;
    const fw: f32 = @floatFromInt(w);
    const fh: f32 = @floatFromInt(h);
    const x0 = fw * @as(f32, @floatCast(c.number(values, "x")));
    const y0 = fh * @as(f32, @floatCast(c.number(values, "y")));
    const radius = @min(fw, fh) * @as(f32, @floatCast(c.number(values, "size")));
    const phase: f32 = @floatCast(2 * std.math.pi * @mod(c.number(c.request(), "t"), c.number(values, "period")) / c.number(values, "period"));
    const moon_x = 1.83 * @cos(phase);
    const moon_y = 0.52 * @sin(phase);
    for (0..h) |i| {
        const yi = @as(f32, @floatFromInt(i)) + 0.5;
        const y = (yi - y0) / radius;
        const sky = blend(.{ 10, 20, 40 }, .{ 28, 68, 88 }, yi / fh);
        for (0..w) |j| {
            const x = (@as(f32, @floatFromInt(j)) + 0.5 - x0) / radius;
            const u = 0.96 * x - 0.28 * y;
            const v = 0.28 * x + 0.96 * y;
            const d = @sqrt(x * x + y * y);
            const ring = @sqrt(u * u + v * v * 12.38);
            const moon = @sqrt((u - moon_x) * (u - moon_x) + (v - moon_y) * (v - moon_y));
            var rgb = blend(sky, .{ 63, 140, 149 }, 0.34 - 0.12 * d);
            // Stable stars in a staggered grid, independent of planet position.
            const step = @max(9, @min(w, h) / 15);
            const seed: usize = ((i / step + 7) *% 2654435761) ^ ((j / step + 23) *% 123456791);
            if (seed % 4 == 1 and i % step == (seed >> 4) % step and j % step == (seed >> 12) % step)
                rgb = .{ 183, 211, 204 };
            if (d < 1.1) {
                const z = @sqrt(@max(0, 1 - d * d));
                const light = 0.44 * z - 0.65 * x - 0.71 * y;
                var body = blend(.{ 183, 57, 53 }, .{ 255, 216, 144 }, 0.33 + light * 0.65);
                const belt = v + 0.20 * z;
                if (belt < -0.28 or (belt > -0.18 and belt < 0.06))
                    body = blend(body, .{ 255, 236, 173 }, 0.28);
                if (belt > 0.20 and belt < 0.26) body = blend(body, .{ 182, 52, 42 }, 0.20);
                body = blend(body, .{ 46, 26, 57 }, 0.22 - 1.1 * light);
                rgb = blend(rgb, body, (1 - d) * radius + 0.5);
            }
            if (v > 0 or d > 1) {
                const edge = @abs(ring - 1.59);
                rgb = blend(rgb, .{ 255, 227, 181 }, (0.14 - edge) * radius * 0.5 + 0.5);
                rgb = blend(rgb, .{ 97, 89, 99 }, (0.013 - @abs(ring - 1.63)) * radius * 0.6 + 0.5);
                rgb = blend(rgb, .{ 129, 205, 197 }, 0.86 - @abs(ring - 1.83) * radius * 0.52);
            }
            if (moon_y > 0 or d > 1) {
                rgb = blend(rgb, .{ 128, 247, 222 }, (0.10 - moon) * radius + 0.5);
            }
            const p = pixels.bytes[4 * (i * w + j) ..][0..4];
            p.* = .{ @intFromFloat(rgb[0]), @intFromFloat(rgb[1]), @intFromFloat(rgb[2]), 255 };
        }
    }
    return pixels.value;
}

export fn ct_draw(raw: *ct.CT, values: ct.Value, view: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const image = c.data(c.preview()) orelse return null;
    @memcpy(b.pixels, image);
    if (c.number(view, "safe") != 0) {
        b.panel(.{ .x = b.w * 0.05, .y = b.h * 0.05, .w = b.w * 0.90, .h = b.h * 0.90 }, 0, 0xc6e7de, 0.54, 1);
    }
    const hit = geometry(c, values, b.w, b.h);
    const targets = b.targets(c) orelse return null;
    if (!targets.add(.{ .key = "planet", .action = "move", .label = "星球", .rect = hit })) return null;
    return targets.output();
}

export fn ct_interact(raw: *ct.CT, values: ct.Value, _: ct.Value, event: ct.Value, gesture: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    const w = c.number(event, "width");
    const h = c.number(event, "height");
    const x = c.number(event, "x");
    const y = c.number(event, "y");
    if (c.matches(event, "phase", "down")) {
        if (!Canvas.hitRect(.{ .x = x, .y = y }, geometry(c, values, w, h))) return reply;
        const drag = c.object() orelse return null;
        if (!c.putNumber(drag, "sx", x) or !c.putNumber(drag, "sy", y) or
            !c.putNumber(drag, "cx", c.number(values, "x")) or !c.putNumber(drag, "cy", c.number(values, "y"))) return null;
        c.put(reply, "gesture", drag);
    } else if (c.get(gesture, "sx") != null) {
        const next = c.clone(values) orelse return null;
        const tx = c.number(gesture, "cx") + (x - c.number(gesture, "sx")) / w;
        const ty = c.number(gesture, "cy") + (y - c.number(gesture, "sy")) / h;
        if (!c.putNumber(next, "x", @min(1, @max(0, tx))) or !c.putNumber(next, "y", @min(1, @max(0, ty)))) return null;
        c.put(reply, "values", next);
    }
    return reply;
}
