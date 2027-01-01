const ct = @import("cutrans");

fn square(x: f64) f64 {
    return x * x;
}

// Each strip is a lamp seen from the audience. Brightness is expressed as
// a percentage of the full lamp output, and is independent of screen size.
export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const frame = c.buffer(w * h * 4) orelse return null;
    const lamps = c.get(projection, "spots");
    const count = c.count(lamps);
    const strips = @max(count, 1);
    for (0..strips) |i| {
        const start = w * i / strips;
        const end = w * (i + 1) / strips;
        if (start == end) continue;
        const brightness = if (count == 0) 0 else c.number(c.at(lamps, i), "percent") / 100;
        for (0..h) |y| {
            const t = (@as(f64, @floatFromInt(y)) + 0.5) / @as(f64, @floatFromInt(h));
            const sky = if (t < 0.79) t * 9 else (1 - t) * 80;
            for (start..end) |x| {
                const u = (2 * @as(f64, @floatFromInt(x - start)) + 1) / @as(f64, @floatFromInt(end - start)) - 1;
                const falloff = @max(0, 1 - square(u / (0.08 + 0.96 * t)));
                const lens = @max(0, 1 - square(u / 0.18) - square((t - 0.16) / 0.022));
                const cone = if (t >= 0.16 and t < 0.79) (0.68 - t * 0.59) * falloff else 0;
                const pool = @max(0, 1 - square(u / 0.86) - square((t - 0.79) / 0.073));
                const light = brightness * @min(1, lens + cone + 0.76 * pool);
                frame.bytes[4 * (y * w + x) ..][0..4].* = .{
                    @intFromFloat(12 + sky + light * 223),
                    @intFromFloat(18 + sky + light * 159),
                    @intFromFloat(31 + 1.3 * sky + light * 67),
                    255,
                };
            }
        }
    }
    return frame.value;
}
