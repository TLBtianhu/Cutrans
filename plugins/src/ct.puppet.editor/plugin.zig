const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const C = ct.Call;
const pose = @import("pose");
const visibility = @import("visibility");
const mesh = pose.mesh;
const Pin = mesh.Pin;
const Size = mesh.Size;
const f = pose.f;
const u = pose.u;
const sizeOf = pose.sizeOf;
const evaluate = pose.evaluate;
const L = ct.Layers;

fn radius(s: Size, scale: f64) f64 {
    return std.math.clamp(@floor(f(@min(s.w, s.h)) * 0.018), 5 * scale, 8 * scale);
}

fn mark(p: []u8, s: Size, pin: Pin, selected: bool, scale: f64) void {
    const r = radius(s, scale);
    const x = pin.tx;
    const y = pin.ty;
    const left = @max(0, x - r - 1);
    const top = @max(0, y - r - 1);
    const right = @min(f(s.w), @ceil(x + r + 1));
    const bottom = @min(f(s.h), @ceil(y + r + 1));
    if (left >= right or top >= bottom) return;
    for (u(top)..u(bottom)) |j| for (u(left)..u(right)) |i| {
        const d = std.math.hypot(f(i) + 0.5 - x, f(j) + 0.5 - y);
        if (d > r + 0.5) continue;
        const ink: [3]u8 = if (d > r - 1.7 * scale or d < r * 0.25) .{ 29, 33, 54 } else if (selected) .{ 75, 244, 232 } else .{ 255, 197, 55 };
        L.over(p[4 * (j * s.w + i) ..][0..4], &ink, @intFromFloat(255 * @min(1, r + 0.5 - d)));
    };
}

fn visibleCanvas(c: C, v: V, view: V, styles: bool) V {
    return visibility.layers(c, view, pose.readCanvas(c, v, styles));
}

fn layerShown(c: C, layer: V) bool {
    const style = L.style(c, layer) orelse return false;
    return style.visible != 0 and style.dependency == 0 and style.opacity > 0;
}

fn pinShown(c: C, layers: V, view: V, pin: V) bool {
    const id = c.slice(c.get(pin, "$id")) orelse return false;
    if (c.matches(view, "hiddenPin", id) or (!c.matches(view, "soloPin", "") and !c.matches(view, "soloPin", id))) return false;
    const layer = c.byKey(layers, c.text(c.get(pin, "layer")) orelse return false);
    return layerShown(c, layer);
}

export fn ct_draw(raw: *ct.CT, v: V, view: V) V {
    const c: C = .{ .raw = raw };
    const size = sizeOf(c, c.request());
    const pins = c.get(v, "pins");
    const n = c.count(pins);
    const guide = if (n != 0 and c.number(view, "mesh") != 0) (c.buffer(4 * size.w * size.h) orelse return null).bytes else null;
    const handles = n != 0 and c.number(view, "handles") != 0;
    const deform = guide != null or visibility.filtered(c, view);
    const canvas = if (deform or handles) visibleCanvas(c, v, view, !deform) orelse return null else null;
    const projection = (if (deform) pose.deform(c, v, canvas, guide) else c.preview()) orelse return null;
    var p: []u8 = undefined;
    const result = L.editorFrame(c, pose.readPicture(c, projection), c.number(view, "paper") != 0, if (guide != null or handles) &p else null) orelse return null;
    if (guide) |g| for (0..size.w * size.h) |i| {
        L.over(p[4 * i ..][0..4], g[4 * i ..][0..3], g[4 * i + 3]);
    };
    if (handles) {
        const selected = c.index(pins, c.get(view, "pin"));
        const layers = c.get(canvas, "layers");
        const t = c.number(c.request(), "t");
        for (0..n) |i| {
            if (selected == i) continue;
            const pin = c.at(pins, i);
            if (pinShown(c, layers, view, pin)) mark(p, size, evaluate(c, pin, size, t), false, c.scale());
        }
        if (selected) |i| {
            const pin = c.at(pins, i);
            if (pinShown(c, layers, view, pin)) mark(p, size, evaluate(c, pin, size, t), true, c.scale());
        }
    }
    return result;
}

fn bindPin(c: C, layers: V, view: V, x: f64, y: f64) V {
    var key = c.get(view, "layer");
    if (c.matches(view, "layer", "")) {
        var i = c.count(layers);
        while (i != 0) {
            i -= 1;
            const layer = c.at(layers, i);
            if (!layerShown(c, layer)) continue;
            key = c.get(layer, "$id");
            break;
        } else return c.fail("本视图中没有可绑定的可见图层");
    } else if (!layerShown(c, c.byKey(layers, c.text(key) orelse return null))) return c.fail("绑定图层已隐藏，请先显示或另选图层");
    const pin = c.object() orelse return null;
    c.put(pin, "layer", key);
    if (!c.putNumber(pin, "x", x) or !c.putNumber(pin, "y", y)) return null;
    c.put(pin, "radius", c.get(view, "radius"));
    return pin;
}

fn posePin(c: C, pin: V, x: f64, y: f64, t: f64) V {
    const keys = c.get(pin, "keys");
    const next = c.array() orelse return null;
    const changed = c.clone(pin) orelse return null;
    var i: usize = 0;
    while (i < c.count(keys) and c.number(c.at(keys, i), "t") < t) : (i += 1) c.append(next, c.at(keys, i));
    const existing = i < c.count(keys) and c.number(c.at(keys, i), "t") == t;
    const key = (if (existing) c.clone(c.at(keys, i)) else c.object()) orelse return null;
    if (!c.putNumber(key, "x", x) or !c.putNumber(key, "y", y) or !c.putNumber(key, "t", t)) return null;
    c.append(next, key);
    if (existing) i += 1;
    while (i < c.count(keys)) : (i += 1) c.append(next, c.at(keys, i));
    c.put(changed, "keys", next);
    return changed;
}

export fn ct_interact(raw: *ct.CT, v: V, view: V, event: V, gesture: V) V {
    const c: C = .{ .raw = raw };
    const size = sizeOf(c, event);
    const t = c.number(event, "t");
    const x = c.number(event, "x") / f(size.w);
    const y = c.number(event, "y") / f(size.h);
    const pins = c.get(v, "pins");
    const reply = c.object() orelse return null;
    const down = c.matches(event, "phase", "down");
    const bind = c.matches(view, "rigTool", "bind");
    if (c.number(view, "handles") == 0) return c.fail("请先打开「显示钉点」再操作");
    const layers = if (down) c.get(visibleCanvas(c, v, view, true) orelse return null, "layers") else null;
    var pin: V = null;
    if (bind and down) {
        if (!c.matches(view, "soloPin", "")) return c.fail("请先清空「独显钉点」再添加钉点");
        const n = c.count(pins);
        if (n >= 128) return c.fail("最多可以绑定 128 个钉点");
        pin = bindPin(c, layers, view, x, y) orelse return null;
        const anchor = c.object() orelse return null;
        if (!c.putNumber(anchor, "newPin", f(n))) return null;
        c.put(reply, "gesture", anchor);
    } else {
        var on_handle = false;
        if (bind) {
            pin = c.at(pins, u(c.number(gesture, "newPin")));
        } else if (down and c.matches(view, "pin", "")) {
            var best = std.math.inf(f64);
            for (0..c.count(pins)) |i| {
                const candidate = c.at(pins, i);
                if (!pinShown(c, layers, view, candidate)) continue;
                const p = evaluate(c, candidate, size, t);
                const d = std.math.hypot(p.tx - x * f(size.w), p.ty - y * f(size.h));
                if (d <= best) {
                    pin = candidate;
                    best = d;
                }
            }
            on_handle = best <= radius(size, c.scale());
        } else pin = c.byKey(pins, c.text(c.get(if (down) view else gesture, "pin")) orelse "");
        if (pin == null) return c.fail("找不到可见钉点，请先添加或显示钉点");
        if (down) {
            if (!pinShown(c, layers, view, pin)) return c.fail("姿态钉点或所在图层已隐藏，请先显示或另选钉点");
            const anchor = c.object() orelse return null;
            c.put(anchor, "pin", c.get(pin, "$id"));
            c.put(reply, "gesture", anchor);
            // First click selects a visible handle. Clicking again with
            // that pin explicitly selected can key it at its current point.
            if (on_handle) {
                const next = c.clone(view) orelse return null;
                c.put(next, "pin", c.get(pin, "$id"));
                c.put(reply, "view", next);
                c.put(anchor, "startX", c.get(event, "x"));
                c.put(anchor, "startY", c.get(event, "y"));
                return reply;
            }
        } else if (!bind and c.get(gesture, "startX") != null) {
            if (c.number(gesture, "startX") == c.number(event, "x") and c.number(gesture, "startY") == c.number(event, "y")) return reply;
            // Once dragging, returning to the down point must also update
            // the draft, otherwise the previous drag sample would stick.
            const anchor = c.object() orelse return null;
            c.put(anchor, "pin", c.get(gesture, "pin"));
            c.put(reply, "gesture", anchor);
        }
        if (bind and c.number(pin, "x") == x and c.number(pin, "y") == y) {
            if (c.count(c.get(pin, "keys")) == 0) return reply;
            pin = c.clone(pin) orelse return null;
            c.put(pin, "keys", c.array() orelse return null);
        } else pin = posePin(c, pin, x, y, t) orelse return null;
    }
    const out = c.clone(v) orelse return null;
    const changed = c.clone(pins) orelse return null;
    if (bind and down) c.append(changed, pin) else if (bind) c.set(changed, u(c.number(gesture, "newPin")), pin) else c.setByKey(changed, c.text(c.get(pin, "$id")) orelse return null, pin);
    c.put(out, "pins", changed);
    c.put(reply, "values", out);
    return reply;
}
