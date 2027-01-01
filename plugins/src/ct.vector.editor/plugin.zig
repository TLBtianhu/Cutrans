const ct = @import("cutrans");
const V = ct.Value;
const C = ct.Call;
const parts_api = @import("parts");
const vec = parts_api.vec;
const text = parts_api.text;
const Transform = parts_api.Transform;

export fn ct_draw(raw: *ct.CT, v: V, view: V) V {
    const c: C = .{ .raw = raw };
    const selected = if (c.number(view, "outline") != 0) c.index(c.get(v, "parts"), c.get(view, "selected")) else null;
    const zoom = c.number(view, "zoom");
    if (zoom == 1 and selected == null) return c.preview();
    return parts_api.paint(c, v, zoom, selected);
}

fn pick(c: C, parts: V, transforms: []const Transform, point: vec.Point) !?usize {
    for (0..transforms.len) |j| {
        const i = transforms.len - j - 1;
        const tr = transforms[i];
        if (!tr.visible) continue;
        const p = c.at(parts, i);
        var path = try parts_api.shape(c, p, tr.world);
        defer path.deinit();
        const line = if (parts_api.color(c, p, "stroke")[3] > 0) c.number(p, "line") else 0;
        if (path.hit(point, parts_api.color(c, p, "fill")[3] > 0, line)) return i;
    }
    return null;
}

export fn ct_interact(raw: *ct.CT, v: V, view: V, event: V, gesture: V) V {
    const c: C = .{ .raw = raw };
    const parts = c.get(v, "parts");
    const reply = c.object() orelse return null;
    if (c.matches(event, "phase", "down")) {
        var storage: [256]Transform = undefined;
        const transforms = parts_api.layout(c, v, parts, event, c.number(view, "zoom"), &storage) orelse return c.fail("ct.vector 变换超限");
        const hit = pick(c, parts, transforms, .{ .x = c.number(event, "x"), .y = c.number(event, "y") }) catch return c.fail("ct.vector 路径拾取失败");
        const next = c.clone(view) orelse return null;
        const key = if (hit) |i| c.get(c.at(parts, i), "$id") else c.str("");
        c.put(next, "selected", key);
        c.put(reply, "view", next);
        const i = hit orelse return reply;
        const m = transforms[i].parent;
        const anchor = c.object() orelse return null;
        const p = c.at(parts, i);
        // Freeze the inverse parent basis. Translation cancels in a delta.
        const det = m.det();
        if (!c.putNumber(anchor, "a", m.d / det) or !c.putNumber(anchor, "b", -m.b / det) or !c.putNumber(anchor, "c", -m.c / det) or !c.putNumber(anchor, "d", m.a / det)) return null;
        c.put(anchor, "part", key);
        c.put(anchor, "x", c.get(event, "x"));
        c.put(anchor, "y", c.get(event, "y"));
        c.put(anchor, "baseX", c.get(p, "x"));
        c.put(anchor, "baseY", c.get(p, "y"));
        c.put(reply, "gesture", anchor);
        return reply;
    }
    if (c.get(gesture, "part") == null) return reply;
    const p = c.byKey(parts, text(c, gesture, "part")) orelse return c.fail("ct.vector 找不到拖动中的部件");
    const dx = c.number(event, "x") - c.number(gesture, "x");
    const dy = c.number(event, "y") - c.number(gesture, "y");
    const x = c.number(gesture, "baseX") + c.number(gesture, "a") * dx + c.number(gesture, "c") * dy;
    const y = c.number(gesture, "baseY") + c.number(gesture, "b") * dx + c.number(gesture, "d") * dy;
    if (x == c.number(p, "x") and y == c.number(p, "y")) return reply;
    const moved = c.clone(p) orelse return null;
    if (!c.putNumber(moved, "x", x) or !c.putNumber(moved, "y", y)) return null;
    c.put(reply, "values", parts_api.replace(c, v, moved) orelse return null);
    return reply;
}
