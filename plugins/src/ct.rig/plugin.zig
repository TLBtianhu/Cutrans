const std = @import("std");
const ct = @import("cutrans");
const rig = @import("demand").rig;
const render = @import("demand").render;
const C = ct.Call;
const V = ct.Value;
const text = rig.text;
const eq = rig.eq;

export fn ct_validate(raw: *ct.CT, v: V) V {
    const c: C = .{ .raw = raw };
    const parts = c.get(v, "parts");
    const n = c.count(parts);
    for (0..n) |i| {
        var up = rig.parent(c, parts, i);
        var steps: usize = 0;
        while (up) |j| {
            if (i == j or steps >= n) return c.str("部件的上级绕成了一圈，请重新选择");
            up = rig.parent(c, parts, j);
            steps += 1;
        }
    }
    const controls = c.get(v, "controls");
    for (0..c.count(controls)) |i| {
        const keys = c.get(c.at(controls, i), "keys");
        for (1..@max(1, c.count(keys))) |j| if (c.number(c.at(keys, j), "t") <= c.number(c.at(keys, j - 1), "t")) return c.str("控制量的关键帧时间须递增");
    }
    const swaps = c.get(v, "swaps");
    for (0..c.count(swaps)) |i| {
        const row = c.at(swaps, i);
        if (c.number(row, "from") >= c.number(row, "to")) return c.str("换图的起始值要小于结束值");
    }
    return null;
}

export fn ct_render(raw: *ct.CT, v: V) V {
    return render(.{ .raw = raw }, v, .{}, raw.request, null);
}

// One stable branch per part and use. A delayed pose samples audio at
// t - lag, while swapping images always samples at the current time.
fn locateSound(c: C, v: V, list: V, from: V) V {
    const q = c.request();
    const parts = c.get(v, "parts");
    var path: [*c]const u8 = text(c, q, "path");
    const control = c.pathRow(v, &path, "controls") orelse return list;
    if (!ct.equal(path, "/source") or !c.matches(control, "auto", "sound")) return list;
    const key = text(c, control, "$id");
    const back = c.number(q, "reverse") != 0;
    for ([2]bool{ false, true }) |swap| {
        const rows = c.get(v, if (swap) "swaps" else "poses");
        var used: [rig.max]bool = @splat(false);
        for (0..c.count(rows)) |i| {
            const row = c.at(rows, i);
            if (!eq(c, row, "control", key)) continue;
            const at = c.index(parts, c.get(row, "part")) orelse continue;
            if (used[at]) continue;
            used[at] = true;
            const part = c.at(parts, at);
            const id = c.get(part, "$id");
            var buf: [80]u8 = undefined;
            const branch = std.fmt.bufPrintSentinel(&buf, "{s}/{s}", .{ if (swap) "swap" else "pose", c.slice(id) orelse return null }, 0) catch return null;
            if (c.get(q, "branch") != null and !c.matches(q, "branch", branch)) continue;
            if (!back and c.get(q, "member") != null and !c.matches(c.get(q, "member"), "key", c.slice(id) orelse return null)) continue;
            const t = rig.controlTime(c.number(from, "t"), if (swap) 0 else c.number(part, "lag"), back);
            const p = ct.MediaLocation.at(c, t) orelse return null;
            if (!c.putText(p, "branch", branch) or !c.putText(c.get(p, "position"), "signal", if (back) "image" else "audio")) return null;
            if (back) c.put(p, "member", c.locationMember("layers", id));
            c.append(list, p);
        }
    }
    return list;
}

export fn ct_locate(raw: *ct.CT, v: V) V {
    const c: C = .{ .raw = raw };
    const q = c.request();
    const from = ct.MediaLocation.input(c) orelse return c.fail("媒体位置无效");
    const list = c.array() orelse return null;
    const parts = c.get(v, "parts");
    if (!c.matches(q, "path", "/source")) return locateSound(c, v, list, from);
    if (c.matches(from, "signal", "audio")) return list;
    const t = c.number(from, "t");
    const branch = c.slice(c.get(q, "branch"));
    const member = c.slice(c.locationKey(q, "layers"));
    if (member == null and branch == null) {
        const p = ct.MediaLocation.at(c, t) orelse return null;
        c.append(list, p);
        return list;
    }
    const back = c.number(q, "reverse") != 0;
    for (0..c.count(parts)) |i| {
        const part = c.at(parts, i);
        const key = c.get(part, "$id");
        const layer = c.get(part, "layer");
        if ((c.text(layer) orelse continue)[0] == 0) continue;
        if (branch) |s| if (!c.matches(part, "$id", s)) continue;
        if (member) |s| if (!c.matches(part, if (back) "layer" else "$id", s)) continue;
        const p = ct.MediaLocation.at(c, t) orelse return null;
        c.put(p, "member", c.locationMember("layers", if (back) key else layer));
        c.put(p, "branch", key);
        if (c.get(from, "x") != null) {
            const w = c.number(from, "width");
            const h = c.number(from, "height");
            const x = c.number(from, "x");
            const y = c.number(from, "y");
            if (!(x >= 0 and y >= 0 and x < w and y < h)) continue;
            var poses: rig.Poses = undefined;
            var wanted: [rig.max]bool = @splat(false);
            wanted[i] = true;
            if (rig.solve(c, v, parts, w, h, t, .{}, &poses, &wanted, .locate)) {
                const m = poses[i].m;
                var pt: rig.Point = .{ .x = x, .y = y };
                if (!m.resting()) {
                    const inverse = m.back() orelse continue;
                    pt = (if (back) m else inverse).map(x, y);
                    if (!(pt.x >= 0 and pt.y >= 0 and pt.x < w and pt.y < h)) continue;
                }
                if (!ct.MediaLocation.point(c, p, pt.x, pt.y)) return null;
            }
        }
        c.append(list, p);
    }
    return list;
}

fn addParts(c: C, v: V) V {
    const source: u64 = @intFromFloat(c.number(v, "source"));
    if (source == 0) return c.fail("请先选择分层图像");
    const list = c.catalog(source, "layers") orelse return null;
    const parts = c.get(v, "parts");
    const rows = c.clone(parts) orelse return null;
    const next = c.clone(v) orelse return null;
    for (0..c.count(list)) |i| {
        const layer = c.at(list, i);
        const key = c.get(layer, "$id");
        for (0..c.count(parts)) |j| {
            if (c.matches(c.at(parts, j), "layer", c.slice(key) orelse return null)) break;
        } else {
            const row = c.object() orelse return null;
            const name = text(c, layer, "name");
            if (!c.putText(row, "name", if (name[0] != 0) name else "部件")) return null;
            c.put(row, "layer", key);
            c.append(rows, row);
        }
    }
    if (c.count(rows) == c.count(parts)) return c.fail("每个图层都已经有部件了");
    if (c.count(rows) > rig.max) return c.fail("最多 128 个部件");
    c.put(next, "parts", rows);
    return next;
}

fn addControls(c: C, v: V) V {
    const Common = struct { name: ct.String, kind: ct.String, every: f64 = 4 };
    const common = [_]Common{ .{ .name = "转头", .kind = "none" }, .{ .name = "点头", .kind = "none" }, .{ .name = "呼吸", .kind = "breathe" }, .{ .name = "眨眼", .kind = "blink", .every = 3.5 }, .{ .name = "张嘴", .kind = "sound" } };
    const rows = c.clone(c.get(v, "controls")) orelse return null;
    const next = c.clone(v) orelse return null;
    const count = c.count(rows);
    for (common) |item| {
        for (0..c.count(rows)) |j| {
            if (eq(c, c.at(rows, j), "name", item.name)) break;
        } else {
            const row = c.object() orelse return null;
            if (!c.putText(row, "name", item.name) or !c.putText(row, "auto", item.kind) or !c.putNumber(row, "every", item.every) or !c.putNumber(row, "depth", 1)) return null;
            c.append(rows, row);
        }
    }
    if (count == c.count(rows)) return c.fail("常用的控制量都已经有了");
    c.put(next, "controls", rows);
    return next;
}

export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c: C = .{ .raw = raw };
    if (ct.equal(name, "parts")) return addParts(c, v);
    if (ct.equal(name, "controls")) return addControls(c, v);
    const t = c.number(c.request(), "t");
    if (t < 0) return c.fail("关键帧的时间不能小于零");
    return rig.keyed(c, v, text(c, args, "control"), t, c.number(args, "value"));
}
