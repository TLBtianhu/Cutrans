const ct = @import("cutrans");
const fx = @import("shared");
const a = ct.audio;
const V = ct.Value;

export fn ct_render(raw: *ct.CT, v: V) V {
    const c = ct.Call{ .raw = raw };
    const target = fx.window(c) orelse return c.fail("音频采样率或窗口超出范围");
    const chain = c.get(v, "chain");
    const n = c.count(chain);
    var stages: [16]fx.Stage = undefined;
    var slots: [16]a.Slot = @splat(.{});
    var sides: [16]u64 = @splat(0);
    if (n > slots.len) return c.fail("效果链最多 16 级");
    for (0..n) |i| {
        const row = c.at(chain, i);
        if (c.text(c.get(row, "$id")) == null) return c.fail("缺少效果行键");
        if (c.number(row, "bypass") != 0) {
            slots[i].bypass = 1;
            continue;
        }
        const effect = c.text(c.get(row, "effect")) orelse return c.fail("缺少音频效果类型");
        if (ct.equal(effect, "processor")) {
            const p = a.processorRead(c, @intFromFloat(c.number(row, "processor"))) orelse return fx.stageError(c, i, "请连接有效的 ct.processor 处理器");
            sides[i] = @intFromFloat(c.number(row, "side"));
            if (sides[i] != 0 and p.sidechain == a.side_none) return fx.stageError(c, i, "此处理器不支持侧链，请断开侧链");
            if (sides[i] == 0 and p.sidechain == a.side_required) return fx.stageError(c, i, "此处理器需要连接侧链音频");
            slots[i].processor = p;
            continue;
        }
        stages[i] = if (ct.equal(effect, "eq")) fx.Stage.equalizer(c, row, target.rate) else if (ct.equal(effect, "width")) fx.Stage.init(target.rate, .{ .width = c.number(row, "width") }) else if (ct.equal(effect, "gain")) fx.Stage.init(target.rate, .{ .level = fx.linear(c.number(row, "gainDb")) }) else if (ct.equal(effect, "clip")) fx.Stage.init(target.rate, .{ .clip = fx.linear(c.number(row, "thresholdDb")) }) else return c.fail("未知音频效果");
        slots[i].processor = &stages[i].base;
    }
    return fx.process(c, v, target, slots[0..n], sides[0..n], null);
}

export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c = ct.Call{ .raw = raw };
    if (!ct.equal(name, "move")) return c.fail("未知效果链动作");
    const chain = c.get(v, "chain");
    const from = c.index(chain, c.get(args, "from")) orelse return c.fail("请选择效果链中已有的两级效果");
    const to = c.index(chain, c.get(args, "to")) orelse return c.fail("请选择效果链中已有的两级效果");
    if (from == to) return v;
    const next = c.clone(v) orelse return c.fail("无法复制效果链");
    const rows = c.clone(chain) orelse return c.fail("无法复制效果链");
    var i = from;
    while (i != to) {
        const adjacent = if (i < to) i + 1 else i - 1;
        c.set(rows, i, c.at(chain, adjacent));
        i = adjacent;
    }
    c.set(rows, to, c.at(chain, from));
    c.put(next, "chain", rows);
    return next;
}
