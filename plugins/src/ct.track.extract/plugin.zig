const ct = @import("cutrans");
const location = @import("location");
const V = ct.Value;

export fn ct_locate(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const from = ct.MediaLocation.input(c) orelse return c.fail("音频位置无效");
    return location.position(c, c.number(from, "t"), null, c.get(values, "track"));
}

export fn ct_render(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const w = ct.audio.window(c, c.request()) orelse return c.fail("单轨取样时间或长度无效");
    const keys = c.array() orelse return c.fail("无法创建单轨请求");
    c.append(keys, c.get(values, "track"));
    const p = ct.audio.multitrackRead(c, @intFromFloat(c.number(values, "source")), w, keys) orelse return c.fail("读取所选音轨失败");
    const row = c.at(c.get(p, "tracks"), 0);
    return ct.audio.value(c, c.get(row, "pcm"), @intFromFloat(c.number(row, "channels")), @intFromFloat(c.number(row, "latency"))) orelse c.fail("无法交付所选音轨");
}
