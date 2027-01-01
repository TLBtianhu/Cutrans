const ct = @import("cutrans");
const V = ct.Value;
const C = ct.Call;
const pose = @import("pose");
const mesh = pose.mesh;
const Pin = mesh.Pin;
const Size = mesh.Size;
const f = pose.f;
const u = pose.u;
const sizeOf = pose.sizeOf;
const evaluate = pose.evaluate;

fn inFrame(s: Size, p: mesh.Point) bool {
    return p.x >= 0 and p.y >= 0 and p.x < f(s.w) and p.y < f(s.h);
}

export fn ct_validate(raw: *ct.CT, v: V) V {
    const c: C = .{ .raw = raw };
    const pins = c.get(v, "pins");
    for (0..c.count(pins)) |i| {
        const p = c.at(pins, i);
        const layer = c.slice(c.get(p, "layer")) orelse "";
        for (0..i) |j| {
            const q = c.at(pins, j);
            if (c.matches(q, "layer", layer) and c.number(p, "x") == c.number(q, "x") and c.number(p, "y") == c.number(q, "y"))
                return c.str("同一图层的钉点不能重合");
        }
        const keys = c.get(p, "keys");
        for (1..@max(1, c.count(keys))) |j| if (c.number(c.at(keys, j - 1), "t") >= c.number(c.at(keys, j), "t")) return c.str("同一钉点的关键帧时间应从早到晚，不能重复");
    }
    return null;
}

export fn ct_locate(raw: *ct.CT, v: V) V {
    const c: C = .{ .raw = raw };
    const q = c.request();
    const from = ct.MediaLocation.input(c) orelse return c.fail("媒体位置无效");
    const list = c.array() orelse return null;
    if (!c.matches(q, "path", "/source") or c.matches(from, "signal", "audio")) return list;
    const t = c.number(from, "t");
    const point = ct.MediaLocation.at(c, t) orelse return null;
    const reverse = c.number(q, "reverse") != 0;
    const pins = c.get(v, "pins");
    var pin = c.locationKey(q, "pins");
    const branch = c.get(q, "branch");
    var selected = c.locationKey(q, "layers");
    if (pin != null or branch != null) {
        const row = c.byKey(pins, c.text(pin orelse branch) orelse return list) orelse return list;
        pin = c.get(row, "$id");
        if (branch != null and !c.matches(q, "branch", c.slice(pin) orelse return list)) return list;
        if (selected != null and !c.matches(row, "layer", c.slice(selected) orelse return list)) return list;
        selected = c.get(row, "layer");
        c.put(point, "branch", pin);
        c.put(point, "member", if (reverse) c.locationMember("pins", pin) else c.locationMember("layers", selected));
    }
    if (c.slice(selected)) |layer| {
        if (c.get(from, "x") != null) {
            const size = sizeOf(c, from);
            const p: mesh.Point = .{ .x = c.number(from, "x"), .y = c.number(from, "y") };
            if (!inFrame(size, p)) return list;
            var local: [128]Pin = undefined;
            var n: usize = 0;
            for (0..c.count(pins)) |i| {
                const row = c.at(pins, i);
                if (!c.matches(row, "layer", layer)) continue;
                local[n] = evaluate(c, row, size, t);
                n += 1;
            }
            var at = p;
            if (mesh.moving(local[0..n])) {
                const grid = mesh.Grid.init(size, local[0..n], u(c.number(v, "cells"))) catch return c.fail("木偶网格分配失败");
                defer grid.deinit();
                at = grid.position(p, reverse) orelse return list;
                if (!inFrame(size, at)) return list;
                if (reverse) {
                    // Reject a source point painted over by a later triangle.
                    const back = grid.position(at, false) orelse return list;
                    if (@abs(back.x - p.x) >= 1e-7 or @abs(back.y - p.y) >= 1e-7) return list;
                }
            }
            if (!ct.MediaLocation.point(c, point, at.x, at.y)) return null;
        }
        if (reverse and pin == null) {
            for (0..c.count(pins)) |i| {
                const row = c.at(pins, i);
                if (!c.matches(row, "layer", layer)) continue;
                const option = c.clone(point) orelse return null;
                const key = c.get(row, "$id");
                c.put(option, "branch", key);
                c.put(option, "member", c.locationMember("pins", key));
                c.append(list, option);
            }
            if (c.count(list) != 0) return list;
        }
    }
    c.append(list, point);
    return list;
}

export fn ct_render(raw: *ct.CT, v: V) V {
    return pose.render(.{ .raw = raw }, v, null);
}
export fn ct_play(raw: *ct.CT, projection: V) V {
    return pose.readPicture(.{ .raw = raw }, projection);
}
