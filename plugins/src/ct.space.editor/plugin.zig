const ct = @import("cutrans");
const scene = raster.scene;
const raster = @import("raster");
const visibility = @import("visibility");
const V = ct.Value;
const Vec = scene.Vec;

// Triangle indices refer to this frame's model list. Resolve them here
// before saving the stable key for a gesture against the complete scene.
fn visibleScene(c: ct.Call, v: V, editor: V) V {
    if (!visibility.filtered(c, editor)) return v;
    const scene_view = c.clone(v) orelse return null;
    const models = c.get(v, "meshes");
    const visible = c.array() orelse return null;
    for (0..c.count(models)) |i| {
        const model = c.at(models, i);
        if (visibility.shown(c, editor, c.get(model, "$id"))) c.append(visible, model);
    }
    c.put(scene_view, "meshes", visible);
    return scene_view;
}

export fn ct_draw(raw: *ct.CT, v: V, editor: V) V {
    const c: ct.Call = .{ .raw = raw };
    const visible = visibleScene(c, v, editor) orelse return null;
    const selected = c.index(c.get(visible, "meshes"), c.get(editor, "selected"));
    if (visible == v and selected == null and c.number(editor, "free") == 0) return c.preview();
    return raster.frame(c, visible, editor, selected);
}

fn putPosition(c: ct.Call, o: V, p: Vec) bool {
    return c.putNumber(o, "x", p.x) and c.putNumber(o, "y", p.y) and c.putNumber(o, "z", p.z);
}

export fn ct_interact(raw: *ct.CT, v: V, editor: V, event: V, gesture: V) V {
    const c: ct.Call = .{ .raw = raw };
    const x = c.number(event, "x");
    const y = c.number(event, "y");
    const w = c.number(event, "width");
    const h = c.number(event, "height");
    const list = c.get(v, "meshes");
    const reply = c.object() orelse return c.fail("无法创建交互结果");
    if (c.matches(event, "phase", "down")) {
        const t = c.number(event, "t");
        const cam = scene.Camera.init(c, v, editor, t, w, h);
        const visible = visibleScene(c, v, editor) orelse return null;
        var s = scene.Scene.build(c, visible, t) catch |err| {
            if (err == error.Cancelled) return null;
            return c.fail("无法创建三角网格");
        };
        defer s.deinit();
        var hit: raster.Hit = .{ .x = x, .y = y };
        raster.draw(c, v, &s, cam, &hit) catch return null;
        const next = c.clone(editor) orelse return c.fail("无法更新选中模型");
        const model = if (hit.id) |i| c.at(c.get(visible, "meshes"), i) else null;
        const selected = (if (model != null) c.get(model, "$id") else c.str("")) orelse return c.fail("无法更新选中模型");
        c.put(next, "selected", selected);
        c.put(reply, "view", next);
        if (hit.id == null and c.number(editor, "free") == 0) return reply;
        const start = c.object() orelse return c.fail("无法保存按下位置");
        if (!c.putNumber(start, "u", x) or !c.putNumber(start, "v", y)) return c.fail("无法保存按下位置");
        if (hit.id == null) {
            if (!c.putNumber(start, "yaw", c.number(editor, "yaw")) or !c.putNumber(start, "pitch", c.number(editor, "pitch")))
                return c.fail("无法保存观察角度");
        } else {
            // Save the plane through the picked point before redrawing a draft.
            c.put(start, "model", selected);
            const scale = 1 / (hit.closest * cam.focal);
            if (!putPosition(c, start, Vec.xyz(c, model)) or !c.putNumber(start, "rx", cam.right.x * scale) or
                !c.putNumber(start, "rz", cam.right.z * scale) or !c.putNumber(start, "ux", cam.up.x * scale) or
                !c.putNumber(start, "uy", cam.up.y * scale) or !c.putNumber(start, "uz", cam.up.z * scale))
                return c.fail("无法保存平移起点");
        }
        c.put(reply, "gesture", start);
        return reply;
    }
    const dx = x - c.number(gesture, "u");
    const dy = c.number(gesture, "v") - y;
    if (c.get(gesture, "yaw") != null) {
        // Quantize just the delta. A click preserves a precise starting angle.
        var yaw = c.number(gesture, "yaw") - @round(dx * 360 * 64 / w) / 64;
        if (yaw > 360) yaw -= 360;
        if (yaw < -360) yaw += 360;
        const pitch = @max(-90, @min(90, c.number(gesture, "pitch") - @round(dy * 180 * 64 / h) / 64));
        const next = c.clone(editor) orelse return c.fail("无法更新观察角度");
        if (!c.putNumber(next, "yaw", yaw) or !c.putNumber(next, "pitch", pitch)) return c.fail("无法更新观察角度");
        c.put(reply, "view", next);
        return reply;
    }
    const id = c.text(c.get(gesture, "model")) orelse return reply;
    const original = c.byKey(list, id) orelse return reply;
    const right = scene.vec(c.number(gesture, "rx"), 0, c.number(gesture, "rz"));
    const up = scene.vec(c.number(gesture, "ux"), c.number(gesture, "uy"), c.number(gesture, "uz"));
    const dest = Vec.xyz(c, gesture).add(right.mul(dx).add(up.mul(dy)));
    const current = Vec.xyz(c, original);
    if (dest.x == current.x and dest.y == current.y and dest.z == current.z) return reply;
    const next = c.clone(v) orelse return c.fail("无法更新模型位置");
    const items = c.clone(list) orelse return c.fail("无法更新模型位置");
    const m = c.clone(original) orelse return c.fail("无法更新模型位置");
    if (!putPosition(c, m, dest)) return c.fail("无法更新模型位置");
    c.setByKey(items, id, m);
    c.put(next, "meshes", items);
    c.put(reply, "values", next);
    return reply;
}
