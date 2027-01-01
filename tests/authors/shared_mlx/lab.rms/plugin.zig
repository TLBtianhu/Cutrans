const ct = @import("cutrans");
const mlx = @import("mlx");

fn root(mean: f64) f64 {
    return @sqrt(mean);
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const pairs: usize = @intFromFloat(c.number(c.request(), "pairs"));
    const high: f32 = @floatCast(c.number(values, "high"));
    const low: f32 = @floatCast(c.number(values, "low"));
    const a = c.allocator();
    const signal = a.alloc(f32, 2 * pairs) catch return c.fail("脉冲缓冲空间不足");
    defer a.free(signal);
    for (signal, 0..) |*v, i| v.* = if (i % 2 == 0) high else low;
    return mlx.measure(c, signal, signal, root);
}

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    return mlx.meter(c, c.number(projection, "level"), .{ 47, 189, 154, 255 });
}
