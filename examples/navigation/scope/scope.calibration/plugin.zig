const ct = @import("cutrans");
const Signal = @import("common").Signal;

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const signal = Signal.read(c, values);
    const w = ct.audio.window(c, c.request()) orelse return c.fail("无效采样区间");
    const pcm = c.buffer(ct.audio.size(w.frames, 1)) orelse return null;
    const samples: [*]align(1) f32 = @ptrCast(pcm.bytes.ptr);
    for (0..w.frames) |i| {
        const frame = w.first + @as(i64, @intCast(i));
        const time = @as(f64, @floatFromInt(frame)) / @as(f64, @floatFromInt(w.rate));
        samples[i] = @floatCast(signal.sample(time));
    }
    return ct.audio.value(c, pcm.value, 1, 0);
}
