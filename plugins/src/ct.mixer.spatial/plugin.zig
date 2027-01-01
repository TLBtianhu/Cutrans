const std = @import("std");
const ct = @import("cutrans");
const ui = @import("console");
const automation = @import("automation");
const Cursor = automation.Cursor;
const fp = ui.fp;
const fmt = ui.fmt;
const V = ct.Value;
const S = ct.String;
const planes = [_]S{ "XY", "XZ", "YZ" };
const axes = [_][2]usize{ .{ 0, 1 }, .{ 0, 2 }, .{ 1, 2 } };
const fields = [_]S{ "x", "y", "z" };
const cx = 169;
const cy = 184;
const radius = 114;

fn switches(i: usize) ui.Switches {
    return .{ .x = 509, .y = 88 + 30 * fp(i) };
}

fn selectedPlane(c: ct.Call, view: V) usize {
    for (planes, 0..) |name, i| if (c.matches(view, "plane", std.mem.span(name))) return i;
    return 0;
}

fn position(c: ct.Call, v: V, row: V, t: f64) automation.Position {
    const out: usize = @intFromFloat(c.number(row, "out"));
    return if (out != 0) automation.speaker(c, c.get(v, "speakers"), out - 1, @intFromFloat(c.number(v, "channels"))) else Cursor.init(c, row, t).pos;
}

fn paint(c: ct.Call, p: ui.Canvas, l: ui.Layout) bool {
    const v = l.v;
    const ink = p.ink;
    const plane = selectedPlane(c, l.view);
    const channels = p.pcm.channels;
    if (!p.top(l, "空间声场")) return false;
    for (planes, 0..) |name, i| {
        const on = plane == i;
        const x = 207 + fp(i) * 34;
        if (on) p.pad(x, 11, 33, 24, 3, ink.control) else p.box(x, 11, 33, 24, 3, ink.stripe);
        p.label(x + 17, 23, 30, 11, if (on) ink.text else ink.muted, name);
    }
    var strongest: usize = 0;
    var solo = false;
    for (0..l.count) |i| {
        if (l.peaks[i] > l.peaks[strongest]) strongest = i;
        if (c.number(c.at(l.rows, i), "solo") != 0) solo = true;
    }
    const t = c.number(c.request(), "t");
    const a = axes[plane][0];
    const b = axes[plane][1];
    var s: [100]u8 = undefined;
    const focus: usize = if (l.focus >= 0) @intCast(l.focus) else strongest;
    const guides = c.number(l.view, "guides") != 0;
    p.box(13, 47, 312, 276, 7, ink.stripe);
    if (guides) {
        for (0..9) |j| {
            const d = (fp(j) - 4) * radius / 4;
            p.box(cx + d, cy - radius, 0.65, 2 * radius, 0, if (j != 4) ink.control else ink.disabled);
            p.box(cx - radius, cy + d, 2 * radius, 0.65, 0, if (j != 4) ink.control else ink.disabled);
        }
        for (1..4) |j| p.circle(cx, cy, radius * fp(j) / 3, false, ink.control);
    }
    p.label(cx, 57, 72, 11, ink.muted, if (b == 2) "上" else "前");
    p.label(cx, 311, 72, 11, ink.muted, if (b == 2) "下" else "后");
    p.label(30, cy, 28, 11, ink.muted, if (a == 0) "左" else "后");
    p.label(308, cy, 28, 11, ink.muted, if (a == 0) "右" else "前");
    for (0..@min(channels, 128)) |i| {
        const sp = automation.speaker(c, c.get(v, "speakers"), i, channels);
        p.box(cx + radius * sp[a] - 4, cy - radius * sp[b] - 4, 8, 8, 1, ink.muted);
    }
    p.label(392, 58, 102, 11, ink.muted, "输入轨");
    p.label(462, 58, 44, 11, ink.muted, "声道");
    p.label(509, 58, 48, 11, ink.muted, "监听");
    p.label(580, 58, 80, 11, ink.muted, "峰值 / dBFS");
    for ([_]bool{ false, true }) |selected| {
        for (0..l.n) |i| {
            const index = l.first + i;
            if (selected != (index == focus)) continue;
            const row = c.at(l.rows, index);
            const pos = position(c, v, row, t);
            const x = cx + radius * pos[a];
            const y = cy - radius * pos[b];
            const line = 88 + 30 * fp(i);
            const dim = c.number(row, "mute") != 0 or (solo and c.number(row, "solo") == 0) or
                (l.monitor.mask.len > 0 and l.monitor.mask[index] != 0);
            const color = if (selected) ink.selected else if (dim) ink.muted else ink.accent;
            if (selected and guides) {
                p.box(cx - radius, y - 0.35, 2 * radius, 0.7, 0, ink.major);
                p.box(x - 0.35, cy - radius, 0.7, 2 * radius, 0, ink.major);
            }
            if (selected) p.circle(x, y, 11, false, color);
            p.circle(x, y, 7, true, color);
            p.label(x, y, 12, 9, ink.background, fmt(&s, "%zu", .{index + 1}));
            p.box(339, line - 13, 287, 26, 4, if (selected) ink.stripe else ink.lane);
            p.titleAt(c, row, index, 391, line, 91, color);
            const out: usize = @intFromFloat(c.number(row, "out"));
            p.label(462, line, 42, 10, ink.muted, if (out != 0) fmt(&s, "→%zu", .{out}) else if (c.number(row, "input") != 0) "定位" else "自动");
            if (!switches(i).show(c, p, l, row)) return false;
            p.peakBar(539, line, 37, l.peaks[index]);
            p.peakLabel(602, line, 43, l.peaks[index]);
        }
    }
    if (l.n != 0 and focus >= l.first and focus < l.first + l.n) {
        const pos = position(c, v, c.at(l.rows, focus), t);
        p.label(169, 341, 304, 11, ink.selected, fmt(&s, "%02zu     X %+.2f      Y %+.2f      Z %+.2f", .{ focus + 1, pos[0], pos[1], pos[2] }));
    } else p.label(169, 341, 304, 11, ink.muted, "点右侧轨名可高亮当前页的轨道");
    if (l.n == 0) p.label(481, 183, 258, 13, ink.muted, "添加输入轨后在左侧拖动圆点");
    p.label(481, 341, 294, 11, ink.muted, if (channels == 2 and c.count(c.get(v, "speakers")) == 0) "默认双声道布局按 X 调整声像或左右平衡" else "方块为扬声器，拖动圆点切换到空间定位");
    return true;
}

export fn ct_draw(raw: *ct.CT, v: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    return ui.draw(c, v, view, false, paint);
}

export fn ct_interact(raw: *ct.CT, v: V, view: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const p = ui.Pointer.init(c, event, gesture) orelse return c.fail("无法初始化声场交互");
    const l = ui.Layout.init(c, v, view, false, p.down);
    const plane = selectedPlane(c, view);
    const a = axes[plane][0];
    const b = axes[plane][1];
    const g = p.gesture;
    if (p.down) {
        if (p.y >= 10 and p.y <= 36) {
            if (p.x >= 207 and p.x < 309) return p.setting(c, view, "plane", c.str(planes[@intFromFloat((p.x - 207) / 34)]));
            return p.pageClick(c, l);
        }
        if (l.n == 0) return p.reply;
        if (p.x >= 339 and p.x <= 626) {
            const slot = @floor((p.y - 73) / 30);
            if (slot < 0 or slot >= fp(l.n) or @abs(p.y - 88 - slot * 30) > 13) return p.reply;
            const i: usize = @intFromFloat(slot);
            if (switches(i).hit(p)) |field| return l.toggle(c, p, l.first + i, field);
            return l.focusAt(c, p, l.first + i);
        }
        if (@abs(p.x - cx) > radius + 9 or @abs(p.y - cy) > radius + 9) return p.reply;
        var best = std.math.inf(f64);
        var index: ?usize = null;
        var start: automation.Position = undefined;
        for (l.first..l.first + l.n) |i| {
            const pos = position(c, v, c.at(l.rows, i), p.t);
            const dx = p.x - cx - pos[a] * radius;
            const dy = p.y - cy + pos[b] * radius;
            const d = dx * dx + dy * dy;
            if (d < best or (d == best and i == l.focus)) {
                index = i;
                best = d;
                start = pos;
            }
        }
        const row = c.at(l.rows, index orelse return c.fail("无法确定混音轨的位置"));
        const key = c.get(row, "$id");
        _ = p.setting(c, view, "focus", key) orelse return null;
        const cursor = Cursor.init(c, row, p.t);
        c.put(g, "key", key);
        if (!cursor.begin(c, true, g) or !c.putNumber(g, "t", p.t) or !c.putNumber(g, "start", start[a]) or
            !c.putNumber(g, "other", start[b]) or !c.putNumber(g, "out", c.number(row, "out")) or
            !c.putNumber(g, "oldX", cursor.pos[a]) or !c.putNumber(g, "oldY", cursor.pos[b])) return null;
        c.put(p.reply, "gesture", g);
    }
    const key = c.text(c.get(g, "key")) orelse return p.reply;
    const input = c.byKey(l.rows, key) orelse return c.fail("按下的混音轨已移除");
    const t = c.number(g, "t");
    const cursor = Cursor.init(c, input, t);
    var first = std.math.clamp((p.x - cx) / radius, -1, 1);
    var second = std.math.clamp((cy - p.y) / radius, -1, 1);
    const reset = @abs(first - c.number(g, "start")) < 1e-12 and @abs(second - c.number(g, "other")) < 1e-12;
    if (reset) {
        first = c.number(g, "oldX");
        second = c.number(g, "oldY");
    }
    const out = if (reset) c.number(g, "out") else 0;
    if (c.number(input, "out") == out and cursor.pos[a] == first and cursor.pos[b] == second) return p.reply;
    const row = l.change(c, p, input) orelse return null;
    if (!c.putNumber(row, "out", out)) return null;
    if (!cursor.write(c, row, t, .{ fields[a], fields[b] }, first, second, reset, g)) return c.fail("无法写入声场自动化，请检查取样时间与关键帧数量");
    return p.reply;
}
