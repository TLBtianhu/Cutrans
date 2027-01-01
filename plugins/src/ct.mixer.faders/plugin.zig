const std = @import("std");
const ct = @import("cutrans");
const ui = @import("console");
const Cursor = @import("automation").Cursor;
const fp = ui.fp;
const fmt = ui.fmt;
const V = ct.Value;
const S = ct.String;

fn amp(db: f64) f64 {
    return std.math.pow(f64, 10, db / 20);
}
fn pitch(l: ui.Layout) f64 {
    return 616 / fp(l.n + 1);
}

fn switches(l: ui.Layout, i: usize) ui.Switches {
    return .{ .x = 12 + (fp(i) + 0.5) * pitch(l), .y = 95, .fader = true, .group = l.group };
}

// Rail travel is in dB even when the labels display amplitude ratios.
fn handle(db: f64) f64 {
    return if (db >= 0) 158 - db * 40 / 24 else if (db >= -18) 158 - db * 5 else 248 + (-18 - db) * 30 / 102;
}
fn gainAt(position: f64) f64 {
    const y = std.math.clamp(position, 118, 278);
    const db = if (y <= 158) (158 - y) * 24 / 40 else if (y <= 248) (158 - y) / 5 else -18 - (y - 248) * 102 / 30;
    return @round(db * 10) / 10;
}

const marks = [_]i32{ 24, 12, 0, -6, -12, -18, -60, -120 };
const actions = [_]S{ "set-plus24", "set-plus12", "set-zero", "set-minus6", "set-minus12", "set-minus18", "set-minus60", "set-minus120" };

fn target(c: ct.Call, p: ui.Canvas, key: S, action: S, x: f64, y: f64, w: f64, h: f64, db: f64, linear: bool) bool {
    const k = p.fit.k;
    return p.targets.?.add(.{ .key = key, .action = action, .unit = if (linear) "×" else "dB", .value = c.num(if (linear) amp(db) else db) orelse return false, .rect = .{ .x = p.fit.x + x * k, .y = p.fit.y + y * k, .w = w * k, .h = h * k } });
}

fn paint(c: ct.Call, p: ui.Canvas, l: ui.Layout) bool {
    const v = l.v;
    const pcm = p.pcm;
    const ink = p.ink;
    if (!p.top(l, "混音推子")) return false;
    for ([_]bool{ false, true }, 0..) |group, i| {
        const on = l.group == group;
        const x = 207 + fp(i) * 51;
        if (on) p.pad(x, 11, 50, 24, 3, ink.control) else p.box(x, 11, 50, 24, 3, ink.stripe);
        p.label(x + 25.5, 23, 47, 11, if (on) ink.text else ink.muted, if (group) "编组" else "输入");
    }
    const linear = c.matches(l.view, "unit", "倍率");
    var text: [96]u8 = undefined;
    var peak = [_]f64{ 0, 0 };
    for (0..pcm.window.frames) |frame| {
        for (0..pcm.channels) |j| {
            const side = if (pcm.channels == 2) j else 0;
            peak[side] = @max(peak[side], @abs(pcm.samples.?[frame * pcm.channels + j]));
        }
    }
    const stem = ct.abi.ct_index(c.raw, c.get(v, "groups"), c.get(v, "stem"));
    for (0..l.n + 1) |i| {
        const master = i == l.n;
        const index = l.first + i;
        const focus = !master and index == l.focus;
        const x = 12 + (fp(i) + 0.5) * pitch(l);
        const w = pitch(l) - 6;
        const rail = x - 10;
        const row = if (master) null else c.at(l.rows, index);
        const gain = if (master) c.number(v, "masterDb") else Cursor.init(c, row, c.number(c.request(), "t")).db;
        const level = if (master) @max(peak[0], peak[1]) else l.peaks[index];
        const color = if (master) ink.selected else if (l.group) ink.info else ink.accent;
        var path: [256]u8 = undefined;
        const key: S = if (master) "/masterDb" else fmt(&path, if (l.group) "/groups/@%s/gain" else "/tracks/@%s/gain", .{c.text(c.get(row, "$id")) orelse return false});
        p.box(x - w / 2, 48, w, 276, 6, if (master) ink.stripe else if (focus) ink.control else ink.lane);
        p.box(x - w / 2 + 7, 48, w - 14, 2, 0, color);
        if (!master) {
            p.titleAt(c, row, index, x, 65, @min(142, w - 10), if (focus) ink.accent else ink.text);
            if (!switches(l, i).show(c, p, l, row)) return false;
        } else {
            p.label(x, 65, w - 8, 13, ink.selected, "主推子");
            p.label(x, 95, w - 8, 11, ink.muted, if (stem >= 0) fmt(&text, "输出组 %02zd", .{stem + 1}) else fmt(&text, "%u 路输出", .{pcm.channels}));
        }
        p.box(rail - 3.5, 118, 7, 161, 3.5, if (master) ink.selected else ink.line);
        p.box(rail - 3.5, 117, 7, 161, 3.5, ink.major);
        p.box(rail - 1.5, 119, 3, 158, 1.5, ink.background);
        const y = handle(gain);
        if (!target(c, p, key, "drag", rail - 12, y - 9, 24, 18, gain, linear)) return false;
        for (marks, actions, 0..) |mark, action, j| {
            const tick = handle(fp(mark));
            p.box(rail - 14, tick - 0.5, 9, 1, 0, if (mark != 0) ink.disabled else color);
            // Do not claim a scale mark hidden underneath the moving grip.
            if (@abs(tick - y) > 9 and !target(c, p, key, action, rail - 9, tick - 2, 18, 4, fp(mark), linear)) return false;
            if (w >= 105 and (j != 6 or w > 135)) {
                p.label(rail - 30, tick, 24, 9, if (mark != 0) ink.muted else color, if (linear) fmt(&text, "%.3g", .{amp(fp(mark))}) else fmt(&text, "%d", .{mark}));
            }
        }
        p.box(rail - 1, y, 2, 278 - y, 0, color);
        p.box(rail - 13, y - 8, 26, 20, 3, ink.background);
        p.pad(rail - 12, y - 9, 24, 18, 3, if (master) ink.selected else ink.text);
        p.box(rail - 12, y - 1, 24, 2, 0, ink.background);
        p.box(rail - 11, y + 1, 22, 0.7, 0, if (master) ink.trace else ink.key);
        const stereo = master and pcm.channels == 2;
        for (0..@as(usize, if (stereo) 2 else 1)) |side| {
            const ratio = ui.peakRatio(if (stereo) peak[side] else level);
            for (0..32) |j| {
                const shade = if (ratio * 32 < fp(j + 1)) ink.control else if (j >= 31) ink.@"error" else if (j >= 28) ink.selected else ink.accent;
                p.box(x + 7 + fp(side) * 6, 274 - fp(j) * 5, if (stereo) 5 else 9, 4, 0, shade);
            }
        }
        p.label(x, 296, w - 6, 12, ink.text, if (linear) fmt(&text, "× %.4g", .{amp(gain)}) else fmt(&text, "%+.1f dB", .{gain}));
        p.peakLabel(x, 313, w - 6, level);
    }
    const help: S = if (stem >= 0) "作品只输出所选编组，绕过主推子。M/S 仅影响本视图的试听。" else if (l.n == 0) (if (l.group) "在「编组」添加组后，可单独调节每组电平。" else "在「轨道」添加音轨，再选择音源。") else if (l.group) "拖动推子调整编组电平     M 仅监听静音     峰值单位 dBFS" else "拖动推子调整电平     M 监听静音     S 独听     峰值单位 dBFS";
    p.label(320, 341, 610, 11, ink.muted, help);
    return true;
}

export fn ct_draw(raw: *ct.CT, v: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    return ui.draw(c, v, view, true, paint);
}

export fn ct_interact(raw: *ct.CT, v: V, view: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const p = ui.Pointer.init(c, event, gesture) orelse return c.fail("无法初始化推子交互");
    const l = ui.Layout.init(c, v, view, c.matches(view, "strips", "编组"), p.down);
    const g = p.gesture;
    if (p.down) {
        if (p.y >= 10 and p.y <= 36) {
            if (p.x >= 207 and p.x < 309) return p.setting(c, view, "strips", c.str(if (p.x < 258) "输入" else "编组"));
            return p.pageClick(c, l);
        }
        const column = @floor((p.x - 12) / pitch(l));
        const dx = p.x - 12 - (column + 0.5) * pitch(l);
        if (column < 0 or column > fp(l.n) or @abs(dx) > pitch(l) / 2 - 3) return p.reply;
        const col: usize = @intFromFloat(column);
        const index = l.first + col;
        if (col < l.n and p.y >= 52 and p.y <= 78 and !l.group) return l.focusAt(c, p, index);
        if (col < l.n) if (switches(l, col).hit(p)) |field| return l.toggle(c, p, index, field);
        if (p.y < 108 or p.y > 288 or @abs(dx + 10) > 15) return p.reply;
        const initial = if (col == l.n) blk: {
            if (!c.putBool(g, "master", true)) return null;
            break :blk c.number(v, "masterDb");
        } else blk: {
            const row = c.at(l.rows, index);
            c.put(g, "key", c.get(row, "$id"));
            const cursor = Cursor.init(c, row, p.t);
            if (!cursor.begin(c, false, g) or !c.putNumber(g, "t", p.t)) return null;
            break :blk cursor.db;
        };
        if (!c.putNumber(g, "start", initial)) return null;
        const offset = p.y - handle(initial);
        if (@abs(offset) <= 9 and !c.putNumber(g, "offset", offset)) return null;
        c.put(p.reply, "gesture", g);
    }
    const start = c.number(g, "start");
    const finger = p.y - c.number(g, "offset");
    const reset = @abs(finger - handle(start)) < 1e-9;
    const db = if (reset) start else gainAt(finger);
    if (c.number(g, "master") != 0) {
        if (db == c.number(v, "masterDb")) return p.reply;
        const next = c.clone(v) orelse return c.fail("无法修改主推子");
        if (!c.putNumber(next, "masterDb", db)) return null;
        c.put(p.reply, "values", next);
        return p.reply;
    }
    const id = c.text(c.get(g, "key")) orelse return p.reply;
    const input = c.byKey(l.rows, id) orelse return c.fail("按下的混音轨已移除");
    const t = c.number(g, "t");
    const cursor = Cursor.init(c, input, t);
    if (cursor.db == db) return p.reply;
    const row = l.change(c, p, input) orelse return null;
    if (!cursor.write(c, row, t, null, db, 0, reset, g)) return c.fail("无法写入推子自动化，请检查取样时间与关键帧数量");
    return p.reply;
}
