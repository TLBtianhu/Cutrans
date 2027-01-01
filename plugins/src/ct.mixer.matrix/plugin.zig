const ct = @import("cutrans");
const ui = @import("console");
const fp = ui.fp;
const fmt = ui.fmt;
const V = ct.Value;

fn switches(i: usize) ui.Switches {
    return .{ .x = 166, .y = 88 + 30 * fp(i) };
}

fn column(outputs: usize, channels: usize, x: f64) ?usize {
    const col = @floor((x - 224) / 47 + 0.5);
    if (col < 0 or col > 8 or (col != 0 and fp(outputs) + col > fp(channels))) return null;
    return if (col == 0) 0 else outputs + @as(usize, @intFromFloat(col));
}

fn paint(c: ct.Call, p: ui.Canvas, l: ui.Layout) bool {
    const channels: usize = p.pcm.channels;
    const outputs = ui.page(@intFromFloat(c.number(l.view, "outputs")), channels);
    const ink = p.ink;
    if (!p.top(l, "路由矩阵")) return false;
    p.pager(218, 319, "输出", channels, outputs);
    var s: [80]u8 = undefined;
    p.label(56, 58, 85, 11, ink.muted, "输入轨");
    p.label(115, 58, 42, 11, ink.muted, "取声道");
    p.label(166, 58, 53, 11, ink.muted, "监听");
    const columns = 1 + @min(8, channels - outputs);
    for (0..columns) |j| {
        p.label(224 + 47 * fp(j), 58, 44, 11, if (j != 0) ink.text else ink.info, if (j != 0) fmt(&s, "%02zu", .{j + outputs}) else "声像");
    }
    for (0..l.n) |i| {
        const index = l.first + i;
        const focus = index == l.focus;
        const row = c.at(l.rows, index);
        const out: usize = @intFromFloat(c.number(row, "out"));
        const input: usize = @intFromFloat(c.number(row, "input"));
        const y = 88 + 30 * fp(i);
        p.box(12, y - 13, 616, 26, 4, if (focus) ink.control else ink.lane);
        p.titleAt(c, row, index, 56, y - 3.5, 76, if (focus) ink.accent else ink.text);
        p.peakBar(20, y + 8, 72, l.peaks[index]);
        p.label(115, y, 38, 11, ink.muted, if (input != 0) fmt(&s, "%02zu", .{input}) else "自动");
        if (!switches(i).show(c, p, l, row)) return false;
        for (0..columns) |j| {
            const x = 224 + 47 * fp(j);
            const on = out == (if (j != 0) j + outputs else 0);
            if (on) {
                p.pad(x - 21, y - 10, 42, 20, 3, if (j != 0) ink.accent else ink.info);
                p.circle(x, y, 4, true, ink.background);
            } else {
                p.box(x - 21, y - 10, 42, 20, 3, ink.stripe);
                p.circle(x, y, 1.8, true, ink.disabled);
            }
        }
        if (channels <= 7) {
            p.label(600, y, 48, 10, ink.muted, if (c.count(c.get(row, "keys")) != 0) "自动化" else fmt(&s, "%+.1f dB", .{c.number(row, "db")}));
        }
    }
    if (l.n == 0) p.label(320, 185, 560, 14, ink.muted, "先添加输入轨，再为它选择目标声道。");
    p.label(320, 341, 616, 11, ink.muted, "点选或横拖切换输出声道     选「声像」恢复定位或平衡     M 监听静音     S 独听");
    return true;
}

export fn ct_draw(raw: *ct.CT, v: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    return ui.draw(c, v, view, false, paint);
}

export fn ct_interact(raw: *ct.CT, v: V, view: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const p = ui.Pointer.init(c, event, gesture) orelse return c.fail("无法初始化矩阵交互");
    const l = ui.Layout.init(c, v, view, false, p.down);
    const channels: usize = @intFromFloat(c.number(v, "channels"));
    const outputs = ui.page(@intFromFloat(c.number(view, "outputs")), channels);
    const output = column(outputs, channels, p.x);
    if (p.down) {
        if (p.y >= 10 and p.y <= 36) {
            if (@abs(p.x - 218) <= 12 or @abs(p.x - 319) <= 12) {
                const first = ui.page(outputs / 8 + @as(usize, if (p.x < 269) 0 else 2), channels);
                return p.setting(c, view, "outputs", c.num(fp(first / 8 + 1)));
            }
            return p.pageClick(c, l);
        }
        const slot = @floor((p.y - 73) / 30);
        if (slot < 0 or slot >= fp(l.n) or @abs(p.y - 88 - slot * 30) > 13) return p.reply;
        const index = l.first + @as(usize, @intFromFloat(slot));
        if (p.x >= 12 and p.x < 140) return l.focusAt(c, p, index);
        if (switches(index - l.first).hit(p)) |field| return l.toggle(c, p, index, field);
        if (output == null) return p.reply;
        c.put(p.gesture, "key", c.get(c.at(l.rows, index), "$id"));
        c.put(p.reply, "gesture", p.gesture);
    }
    const key = c.text(c.get(p.gesture, "key")) orelse return p.reply;
    const out = fp(output orelse return p.reply);
    const input = c.byKey(l.rows, key) orelse return c.fail("按下的混音轨已移除");
    if (out == c.number(input, "out")) return p.reply;
    const row = l.change(c, p, input) orelse return null;
    if (!c.putNumber(row, "out", out)) return null;
    return p.reply;
}
