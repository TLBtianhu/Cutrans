const ct = @import("cutrans");
const mlx = @import("mlx");

fn signed(mean: f64) f64 {
    return mean;
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const pairs: usize = @intFromFloat(c.number(c.request(), "pairs"));
    const offset: usize = @intFromFloat(c.number(values, "delay"));
    const a = c.allocator();
    const period = 2 * pairs;
    const reference = a.alloc(f32, period) catch return c.fail("参考信号空间不足");
    defer a.free(reference);
    const delayed = a.alloc(f32, period) catch return c.fail("延时信号空间不足");
    defer a.free(delayed);
    for (reference, delayed, 0..) |*x, *y, i| {
        x.* = if (i < pairs) 1 else -1;
        y.* = if ((i + period - offset % period) % period < pairs) 1 else -1;
    }
    return mlx.measure(c, reference, delayed, signed);
}

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    return mlx.meter(c, (1 + c.number(projection, "level")) / 2, .{ 236, 163, 76, 255 });
}
