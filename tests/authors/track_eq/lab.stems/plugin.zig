const ct = @import("cutrans");
const a = ct.audio;

// Two different periodic test sequences plus an isolated marker at frame zero.
fn signal(t: i64, seed: i64, ch: i64) f32 {
    const v = @mod((seed + 11 + 6 * ch) * t + seed * 9 + ch, 127);
    return @as(f32, @floatFromInt(v - 63)) / 256 + @as(f32, if (t == 0) 0.5 else 0);
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const w = a.window(c, c.request()) orelse return c.fail("采样窗口无效");
    const rows = c.get(values, "rows");
    const keys = a.tracksSelect(c, "/rows", rows, c.get(c.request(), "trackKeys")) orelse return c.fail("轨道不存在或重复");
    const output = c.array() orelse return null;
    for (0..c.count(keys)) |i| {
        const row = c.byKey(rows, c.text(c.at(keys, i)) orelse return null) orelse return null;
        const seed: i64 = @intFromFloat(c.number(row, "seed"));
        const gain: f32 = @floatCast(c.number(row, "gain"));
        const lag: u32 = @intFromFloat(c.number(row, "lag"));
        const data = c.buffer(a.size(w.frames, 2)) orelse return null;
        const dst: [*]f32 = @ptrCast(@alignCast(data.bytes.ptr));
        for (0..w.frames) |j| {
            const t = w.first + @as(i64, @intCast(j));
            dst[2 * j] = gain * signal(t, seed, 0);
            dst[2 * j + 1] = gain * signal(t, seed, 1);
        }
        const audio = a.value(c, data.value, 2, lag) orelse return null;
        c.append(output, a.trackValue(c, row, audio, "stereo") orelse return null);
    }
    return a.multitrackValue(c, output, w, c.number(values, "sum") != 0);
}
