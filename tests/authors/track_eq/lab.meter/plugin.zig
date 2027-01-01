const ct = @import("cutrans");
const a = ct.audio;

// Diagnostic bridge: retain every Float32 bit, including the sign of zero.
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const w = a.window(c, c.request()) orelse return null;
    const source: u64 = @intFromFloat(c.number(values, "source"));
    const group = a.multitrackRead(c, source, w, c.get(c.request(), "trackKeys")) orelse return c.fail("无法读取分轨");
    const result = c.object() orelse return null;
    inline for (.{ "latency", "additive" }) |field| c.put(result, field, c.get(group, field));
    const tracks = c.get(group, "tracks");
    const out = c.array() orelse return null;
    for (0..c.count(tracks)) |i| {
        const row = c.at(tracks, i);
        const item = c.object() orelse return null;
        inline for (.{ "$id", "name", "latency", "channels", "layout" }) |field| c.put(item, field, c.get(row, field));
        const pcm = a.read(c, row, w) orelse return null;
        const bits = c.array() orelse return null;
        for (pcm.samples.?[0 .. @as(usize, w.frames) * pcm.channels]) |v| {
            const word: u32 = @bitCast(v);
            c.append(bits, c.num(@floatFromInt(word)) orelse return null);
        }
        c.put(item, "bits", bits);
        c.append(out, item);
    }
    c.put(result, "tracks", out);
    return result;
}
