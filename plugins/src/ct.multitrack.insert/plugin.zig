const ct = @import("cutrans");
const audio = ct.audio;
const V = ct.Value;

// The public directory fixes the order even when the tracks need different
// sample windows. Independent stems must stay independent in every subset.
const Input = struct {
    source: u64,
    additive: ?bool = null,

    fn read(input: *Input, c: ct.Call, w: audio.Window, keys: V) V {
        const group = audio.multitrackRead(c, input.source, w, keys) orelse return c.fail("分轨来源与所选音轨或采样窗口不符");
        const additive = c.number(group, "additive") != 0;
        if (input.additive) |prior| if (prior != additive) return c.fail("来源在分轨取样时改变了重加方式");
        input.additive = additive;
        return group;
    }
};

fn processTrack(c: ct.Call, input: *Input, target: audio.Window, key: V, chain: V) V {
    const alloc = c.allocator();
    const n = c.count(chain);
    const slots = alloc.alloc(audio.Slot, n) catch return c.fail("无法创建处理器链");
    defer alloc.free(slots);
    const stages = alloc.alloc(audio.Window, n) catch return c.fail("无法创建采样窗口");
    defer alloc.free(stages);
    for (slots, 0..) |*slot, i| {
        const row = c.at(chain, i);
        const effect = audio.processorRead(c, @intFromFloat(c.number(row, "effect"))) orelse return c.fail("无法读取插入的处理器");
        const wired = c.number(row, "side") != 0;
        if (wired and effect.sidechain == audio.side_none) return c.fail("此处理器不接受侧链输入");
        if (!wired and effect.sidechain == audio.side_required) return c.fail("请给此处理器连接侧链输入");
        slot.* = .{ .processor = effect };
    }
    const window = audio.plan(slots, target, stages) orelse return c.fail("处理器的采样窗口、采样率或声道不匹配");
    const one = c.array() orelse return null;
    c.append(one, key);
    const group = input.read(c, window, one) orelse return null;
    const row = c.at(c.get(group, "tracks"), 0);
    const pcm = audio.read(c, row, window) orelse return c.fail("音轨的采样窗口无效");
    for (slots, stages, 0..) |*slot, stage, i| {
        const side: u64 = @intFromFloat(c.number(c.at(chain, i), "side"));
        if (side != 0) slot.sidechain = audio.takeAudio(c, side, stage) orelse return c.fail("无法读取处理器的侧链");
    }
    const result = audio.chainAudio(c, slots, target, pcm) orelse return c.fail("请检查声道、侧链和处理器的输出");
    return audio.trackValue(c, row, result, c.text(c.get(row, "layout")) orelse return null);
}

export fn ct_render(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const w = audio.window(c, c.request()) orelse return c.fail("音频采样窗口无效");
    var input = Input{ .source = @intFromFloat(c.number(values, "source")) };
    const keys = c.get(c.request(), "trackKeys");
    const rows = c.get(values, "inserts");
    const chains = c.object() orelse return null;
    for (0..c.count(rows)) |i| {
        const row = c.at(rows, i);
        const key = c.get(row, "track");
        if (!audio.trackRequested(c, keys, key) or c.number(row, "bypass") != 0) continue;
        const name = c.text(key) orelse return null;
        const chain = c.get(chains, name) orelse blk: {
            const list = c.array() orelse return null;
            c.put(chains, name, list);
            break :blk list;
        };
        c.append(chain, row);
    }
    if (c.count(chains) == 0) return input.read(c, w, keys);

    const query = c.object() orelse return null;
    c.put(query, "keys", keys);
    const catalog = c.catalogQuery(input.source, "tracks", query) orelse return c.fail("无法读取分轨目录");
    if (!audio.trackKeysValid(c, catalog, keys)) return c.fail("音轨键重复或不存在");

    // A single ordinary window serves every untouched track. Empty keys
    // would mean "all tracks", so skip that read when all need processing.
    const direct = c.array() orelse return null;
    for (0..c.count(catalog)) |i| {
        const key = c.get(c.at(catalog, i), "$id");
        if (c.get(chains, c.text(key) orelse return null) == null) c.append(direct, key);
    }
    const unchanged = if (c.count(direct) != 0) input.read(c, w, direct) orelse return null else null;
    const out = c.array() orelse return null;
    for (0..c.count(catalog)) |i| {
        if (c.cancelled()) return null;
        const key = c.get(c.at(catalog, i), "$id");
        const name = c.text(key) orelse return null;
        const row = if (c.get(chains, name)) |chain|
            processTrack(c, &input, w, key, chain)
        else
            c.byKey(c.get(unchanged, "tracks"), name);
        c.append(out, row orelse return null);
    }
    const additive = input.additive orelse return c.fail("缺少分轨重加方式");
    return audio.multitrackValue(c, out, w, additive) orelse c.fail("插入效果后的分轨无效");
}
