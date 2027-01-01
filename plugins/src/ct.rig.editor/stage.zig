const std = @import("std");
const ct = @import("cutrans");
const rig = @import("demand").rig;
const render = @import("demand").render;
const visibility = @import("visibility");
const keyed = rig.keyed;
const C = ct.Call;
const V = ct.Value;
const L = ct.Layers;
const P = rig.Point;
const text = rig.text;
const eq = rig.eq;

fn trialOf(c: C, view: V) rig.Trial {
    if (c.matches(view, "tool", "joint")) return .{ .rest = true };
    if (c.matches(view, "tool", "key") or c.number(view, "trial") == 0) return .{};
    return .{ .control = c.text(c.get(view, "control")), .value = c.number(view, "value") };
}

// A joint without a source layer is a valid controller. Keep its transform
// in the solve even when its handle is hidden in this view.
fn shown(c: C, view: V, part: V) bool {
    return c.number(part, "hidden") == 0 and visibility.shown(c, view, c.get(part, "$id"));
}

const Stage = struct {
    pixels: []u8,
    w: f64,
    h: f64,
    // Handles have an outline. Bones use a lighter, translucent stroke.
    fn stroke(s: Stage, a: P, end: ?P, r: f64, ink: [3]u8) void {
        const b = end orelse a;
        const x0 = @max(0, @min(a.x, b.x) - r - 1);
        const y0 = @max(0, @min(a.y, b.y) - r - 1);
        const x1 = @min(s.w, @ceil(@max(a.x, b.x) + r + 1));
        const y1 = @min(s.h, @ceil(@max(a.y, b.y) + r + 1));
        if (!(x0 < x1 and y0 < y1)) return;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const len = std.math.hypot(dx, dy);
        const alpha: f64 = if (end == null) 255 else 200;
        for (@as(usize, @intFromFloat(y0))..@intFromFloat(y1)) |j| for (@as(usize, @intFromFloat(x0))..@intFromFloat(x1)) |i| {
            const x = rig.f(i) + 0.5 - a.x;
            const y = rig.f(j) + 0.5 - a.y;
            const u = if (len > 0) std.math.clamp((x * dx + y * dy) / (len * len), 0, 1) else 0;
            const d = std.math.hypot(x - u * dx, y - u * dy);
            if (d >= r + 0.5) continue;
            const color: [3]u8 = if (end == null and d > r - 1.4) .{ 20, 24, 36 } else ink;
            L.over(s.pixels[4 * (j * @as(usize, @intFromFloat(s.w)) + i) ..][0..4], &color, @intFromFloat(alpha * @min(1, r + 0.5 - d)));
        };
    }
};

pub fn draw(c: C, v: V, view: V) V {
    const w = c.number(c.request(), "width");
    const h = c.number(c.request(), "height");
    const parts = c.get(v, "parts");
    const n = c.count(parts);
    const trial = trialOf(c, view);
    const t = c.number(c.request(), "t");
    var poses: rig.Poses = undefined;
    if (!rig.solve(c, v, parts, w, h, t, trial, &poses, null, .draw)) return null;
    const layers = render(c, v, trial, L.request(c, null, null) orelse return null, &poses) orelse return null;
    const flat = L.picture(c, visibility.layers(c, view, layers) orelse return null) orelse return null;
    var s: Stage = .{ .pixels = undefined, .w = w, .h = h };
    const out = L.editorFrame(c, flat, c.number(view, "paper") != 0, &s.pixels) orelse return null;
    const k = c.scale();
    const chosen = c.index(parts, c.get(view, "part"));
    const gold = [3]u8{ 255, 197, 55 };
    const mint = [3]u8{ 95, 240, 220 };
    const key = c.matches(view, "tool", "key");
    if (c.number(view, "bones") != 0 and !key) {
        for (0..n) |i| {
            const up = rig.parent(c, parts, i) orelse continue;
            if (!shown(c, view, c.at(parts, i)) or !shown(c, view, c.at(parts, up))) continue;
            s.stroke(poses[up].joint(), poses[i].joint(), 1.2 * k, .{ 255, 220, 150 });
        }
        for (0..n) |i| {
            if (chosen == i or !shown(c, view, c.at(parts, i))) continue;
            s.stroke(poses[i].joint(), null, 5 * k, gold);
        }
        if (chosen) |i| if (shown(c, view, c.at(parts, i))) s.stroke(poses[i].joint(), null, 6.5 * k, mint);
    }
    if (key) {
        const control = c.byKey(c.get(v, "controls"), text(c, view, "control")) orelse return out;
        const value = rig.control(c, control, t) orelse return null;
        const y = h - 18 * k;
        const a: P = .{ .x = 24 * k, .y = y };
        const b: P = .{ .x = w - 24 * k, .y = y };
        const grey = [3]u8{ 120, 140, 165 };
        s.stroke(a, b, 7 * k, .{ 16, 22, 31 });
        s.stroke(a, b, k, grey);
        s.stroke(.{ .x = w / 2, .y = y - 5 * k }, .{ .x = w / 2, .y = y + 5 * k }, k, grey);
        s.stroke(.{ .x = a.x + (b.x - a.x) * (std.math.clamp(value, -1, 1) + 1) / 2, .y = y }, null, 7 * k, mint);
    }
    return out;
}

// Reuse the exact trial pose used for drawing. Merge alpha only to account
// for the previous part, mask and clipping when picking a single pixel.
fn partAt(c: C, v: V, view: V, poses: *rig.Poses, w: f64, h: f64, x: f64, y: f64) ?usize {
    if (!(x >= 0 and x < w and y >= 0 and y < h)) return null;
    const point: ct.Region = .{ .x = @intFromFloat(x), .y = @intFromFloat(y), .width = 1, .height = 1 };
    const q = L.request(c, null, point) orelse return null;
    const frame = render(c, v, .{}, q, poses) orelse return null;
    const layers = c.get(visibility.layers(c, view, frame) orelse return null, "layers");
    var previous = [1]u8{0};
    var hit: ?usize = null;
    for (0..c.count(layers)) |i| {
        const layer = c.at(layers, i);
        var style = L.style(c, layer) orelse return null;
        const data = L.data(c, layer, 1) orelse return null;
        const candidate = style.dependency == 0;
        style.dependency = 1;
        if (!L.merge(null, &previous, data, style)) return null;
        if (candidate and previous[0] > 40) hit = i;
    }
    return hit;
}
fn keep(x: f64, step: f64) f64 {
    return @round(x / step) * step;
}

pub fn interact(c: C, v: V, view: V, event: V, previous: V) V {
    const w = c.number(event, "width");
    const h = c.number(event, "height");
    const t = c.number(event, "t");
    const x = c.number(event, "x");
    const y = c.number(event, "y");
    const k = c.scale();
    const reply = c.object() orelse return null;
    const parts = c.get(v, "parts");
    const down = c.matches(event, "phase", "down");
    const joint = c.matches(view, "tool", "joint");
    if (c.matches(view, "tool", "key")) {
        var value = std.math.clamp((x - 24 * k) / @max(1, w - 48 * k) * 2 - 1, -1, 1);
        if (@abs(value) < 0.03) value = 0;
        const next = keyed(c, v, text(c, view, "control"), @max(0, t), keep(value, 0.01)) orelse return null;
        c.put(reply, "values", next);
        return reply;
    }
    const control = c.byKey(c.get(v, "controls"), text(c, view, "control"));
    var gesture = previous;
    if (down) {
        const at = c.index(parts, c.get(view, "part"));
        var poses: rig.Poses = undefined;
        if (!rig.solve(c, v, parts, w, h, t, trialOf(c, view), &poses, null, .draw)) return null;
        var hit: ?usize = null;
        var best = 11 * k;
        if (c.number(view, "bones") != 0) for (0..c.count(parts)) |i| {
            if (!shown(c, view, c.at(parts, i))) continue;
            const p = poses[i].joint();
            const d = std.math.hypot(p.x - x, p.y - y) - rig.f(@intFromBool(i == at));
            if (d <= best) {
                best = d;
                hit = i;
            }
        };
        const handle = hit != null;
        if (!handle) {
            if (joint and at != null) {
                if (!shown(c, view, c.at(parts, at.?))) return c.fail("选中的部件已隐藏，请先显示或另选部件");
                hit = at;
            } else hit = partAt(c, v, view, &poses, w, h, x, y);
        }
        const index = hit orelse return reply;
        const seen = c.clone(view) orelse return null;
        gesture = c.object() orelse return null;
        const part = c.at(parts, index);
        c.put(seen, "part", c.get(part, "$id"));
        c.put(reply, "view", seen);
        c.put(gesture, "part", c.get(part, "$id"));
        const p = poses[index].joint();
        const rows = c.get(v, "poses");
        var was: V = null;
        for (0..c.count(rows)) |i| {
            const row = c.at(rows, i);
            if (!eq(c, row, "part", text(c, part, "$id")) or control == null or !eq(c, row, "control", text(c, control, "$id"))) continue;
            was = row;
            break;
        }
        if (!c.putNumber(gesture, "x", x) or !c.putNumber(gesture, "y", y) or !c.putNumber(gesture, "jx", p.x) or !c.putNumber(gesture, "jy", p.y) or !c.putNumber(gesture, "slide", rig.f(@intFromBool(handle)))) return null;
        inline for (.{ "wasX", "wasY", "wasAngle" }, .{ "x", "y", "angle" }) |key, field| {
            if (!c.putNumber(gesture, key, c.number(was, field))) return null;
        }
        c.put(reply, "gesture", gesture);
        if (!joint or handle) return reply;
    }
    const selected = text(c, gesture, "part");
    const part = c.byKey(parts, selected) orelse return reply;
    const next = c.clone(v) orelse return null;
    if (joint) {
        const rows = c.clone(parts) orelse return null;
        const changed = c.clone(part) orelse return null;
        if (!c.putNumber(changed, "px", keep(x / w, 0.0005)) or !c.putNumber(changed, "py", keep(y / h, 0.0005))) return null;
        c.setByKey(rows, selected, changed);
        c.put(next, "parts", rows);
        c.put(reply, "values", next);
        return reply;
    }
    const dx = x - c.number(gesture, "x");
    const dy = y - c.number(gesture, "y");
    if (std.math.hypot(dx, dy) < 2 * k) return reply;
    if (control == null) return c.fail("先选一个控制量，再摆它的姿势");
    var value = c.number(view, "value");
    if (c.number(view, "trial") == 0 or @abs(value) < 0.05) return c.fail("打开「试姿势」，并让试的值不等于零");
    const rows = c.clone(c.get(v, "poses")) orelse return null;
    var slot: usize = 0;
    var row: V = null;
    while (slot < c.count(rows)) : (slot += 1) {
        const r = c.at(rows, slot);
        if (eq(c, r, "part", selected) and eq(c, r, "control", text(c, control, "$id"))) {
            row = c.clone(r) orelse return null;
            break;
        }
    }
    if (row == null) {
        row = c.object() orelse return null;
        c.put(row, "part", c.get(part, "$id"));
        c.put(row, "control", c.get(control, "$id"));
    }
    if (c.matches(row, "side", "minus")) value = -value;
    if (c.number(gesture, "slide") != 0) {
        if (!c.putNumber(row, "x", keep(c.number(gesture, "wasX") + dx / w / value, 0.0005)) or
            !c.putNumber(row, "y", keep(c.number(gesture, "wasY") + dy / h / value, 0.0005))) return null;
    } else {
        const jx = c.number(gesture, "jx");
        const jy = c.number(gesture, "jy");
        var turn = std.math.atan2(y - jy, x - jx) - std.math.atan2(c.number(gesture, "y") - jy, c.number(gesture, "x") - jx);
        if (turn > std.math.pi) turn -= std.math.tau;
        if (turn < -std.math.pi) turn += std.math.tau;
        if (!c.putNumber(row, "angle", keep(c.number(gesture, "wasAngle") + turn * 180 / std.math.pi / value, 0.1))) return null;
    }
    if (slot < c.count(rows)) c.set(rows, slot, row) else c.append(rows, row);
    c.put(next, "poses", rows);
    c.put(reply, "values", next);
    return reply;
}
