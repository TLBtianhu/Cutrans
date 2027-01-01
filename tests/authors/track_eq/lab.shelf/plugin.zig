const ct = @import("cutrans");
const a = ct.audio;
const V = ct.Value;

// Symmetric 3-tap FIR. The high band's gain varies with the current
// sidechain peak, with one shared control value across all main channels.
fn shelf(c: ct.Call, target: V, w: a.Window, ext: a.Window, side: ?a.PCM, amount: f64) V {
    const main = a.read(c, target, ext) orelse return c.fail("主轨输入无效");
    const buf = c.buffer(a.size(w.frames, main.channels)) orelse return c.fail("无法分配输出");
    const dst: [*]f32 = @ptrCast(@alignCast(buf.bytes.ptr));
    const x = main.samples.?;
    const width = main.channels;
    for (0..w.frames) |i| {
        var peak: f64 = 0;
        if (side) |s| {
            for (s.samples.?[i * s.channels .. (i + 1) * s.channels]) |v| peak = @max(peak, @abs(v));
        }
        const k = amount / (1 + peak);
        for (0..width) |ch| {
            const j = i * width + ch;
            const now: f64 = x[j + width];
            const hp = (2 * now - x[j] - x[j + 2 * width]) * 0.25;
            dst[j] = @floatCast(now + k * hp);
        }
    }
    if (main.latency == 0xffffffff) return c.fail("主轨时延溢出");
    const latency = @max(main.latency + 1, if (side) |s| s.latency else 0);
    const audio = a.value(c, buf.value, width, latency) orelse return null;
    return a.trackValue(c, target, audio, c.text(c.get(target, "layout")) orelse return null);
}

export fn ct_render(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const w = a.window(c, c.request()) orelse return c.fail("无效采样窗口");
    const keys = c.get(c.request(), "trackKeys");
    const source: u64 = @intFromFloat(c.number(values, "source"));
    const target = c.get(values, "target");
    if (!a.trackRequested(c, keys, target) or c.number(values, "bypass") != 0 or c.number(values, "amount") == 0)
        return a.multitrackRead(c, source, w, keys) orelse c.fail("无法读取原轨");

    // Query the selected descriptors without forcing PCM on unselected rows.
    const query = c.object() orelse return null;
    c.put(query, "keys", keys);
    const catalog = c.catalogQuery(source, "tracks", query) orelse return c.fail("轨道目录不可用");
    if (!a.trackKeysValid(c, catalog, keys)) return c.fail("轨道不存在或重复");
    const target_key = c.slice(target) orelse return null;
    const side_id = c.get(values, "side");
    const side_key = c.text(side_id) orelse return null;
    const regular = c.array() orelse return null;
    for (0..c.count(catalog)) |i| {
        const row = c.at(catalog, i);
        if (!c.matches(row, "$id", target_key)) c.append(regular, c.get(row, "$id"));
    }
    // A sidechain also selected for output is read only once.
    if (side_key[0] != 0 and (c.byKey(catalog, side_key) == null or ct.equal(side_key, target_key)))
        c.append(regular, side_id);

    const single = c.array() orelse return null;
    c.append(single, target);
    const ext = w.expand(1, 1) orelse return c.fail("无法扩展采样窗口");
    const wet = a.multitrackRead(c, source, ext, single) orelse return c.fail("处理轨道不可读");
    const sum = c.number(wet, "additive") != 0;
    var dry: V = null;
    if (c.count(regular) != 0) {
        const group = a.multitrackRead(c, source, w, regular) orelse return c.fail("直通或侧链轨道不可读");
        if ((c.number(group, "additive") != 0) != sum) return c.fail("上游重加声明不一致");
        dry = c.get(group, "tracks");
    }
    const side: ?a.PCM = if (side_key[0] != 0)
        a.read(c, c.byKey(dry, side_key), w) orelse return c.fail("侧链音频无效")
    else
        null;
    const processed = shelf(c, c.at(c.get(wet, "tracks"), 0), w, ext, side, c.number(values, "amount")) orelse return null;
    const result = c.array() orelse return null;
    for (0..c.count(catalog)) |i| {
        const row = c.at(catalog, i);
        const key = c.text(c.get(row, "$id")) orelse return null;
        c.append(result, if (ct.equal(key, target_key)) processed else c.byKey(dry, key) orelse return null);
    }
    return a.multitrackValue(c, result, w, sum) orelse c.fail("均衡输出无效");
}
