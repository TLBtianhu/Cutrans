const ct = @import("cutrans");
const V = ct.Value;
const P = ct.Canvas.Point;
const walls = [_][:0]const u8{ "北", "东", "南", "西" };

fn heading(c: ct.Call, input: V) ?usize {
    if (c.get(input, "wall") == null) return 0;
    for (walls, 0..) |name, i| if (c.matches(input, "wall", name)) return i;
    return null;
}

// 入口左转一面，出口逆向右转一面。右侧通道同理。
fn turn(i: usize, left: bool, reverse: bool) usize {
    return (i + @as(usize, if (left != reverse) 3 else 1)) % walls.len;
}

fn direction(c: ct.Call, i: usize) V {
    const obj = c.object() orelse return null;
    if (!c.putText(obj, "wall", walls[i].ptr)) return null;
    return obj;
}

export fn ct_locate(raw: *ct.CT, _: V) V {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    const hits = c.array() orelse return null;
    if (c.get(q, "branch") != null) return hits;
    const left = c.matches(q, "path", "/left");
    if (!left and !c.matches(q, "path", "/right")) return hits;
    const here = heading(c, c.get(q, "position")) orelse return hits;
    const next = turn(here, left, c.number(q, "reverse") != 0);
    c.append(hits, c.locationHit(direction(c, next) orelse return null) orelse return null);
    return hits;
}

export fn ct_render(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const here = heading(c, c.request()) orelse return c.fail("请选择东南西北之一");
    const result = direction(c, here) orelse return null;
    for ([_]ct.String{ "left", "right" }, 0..) |key, side| {
        const id: u64 = @intFromFloat(c.number(values, key));
        if (id == 0) continue;
        const query = direction(c, turn(here, side == 0, false)) orelse return null;
        const room = c.read(id, query) orelse return null;
        c.put(result, key, room);
    }
    return result;
}

fn marker(w: f64, h: f64, i: usize) P {
    const r = @min(w, h) * 0.34;
    const x = [_]f64{ 0, 1, 0, -1 };
    const y = [_]f64{ -1, 0, 1, 0 };
    return .{ .x = w * 0.5 + x[i] * r, .y = h * 0.5 + y[i] * r };
}

export fn ct_draw(raw: *ct.CT, _: V, _: V) V {
    const c = ct.Call{ .raw = raw };
    const b = ct.Canvas.init(c) orelse return null;
    const i = heading(c, c.get(c.request(), "position")) orelse return c.fail("未识别的朝向");
    const center = P{ .x = b.w / 2, .y = b.h / 2 };
    const targets = b.targets(c) orelse return null;
    const radius = @min(15, @min(b.w, b.h) * 0.07);
    for (walls, 0..) |name, k| {
        const p = marker(b.w, b.h, k);
        b.stroke(center, p, if (k == i) b.ink.accent else b.ink.major, 1, if (k == i) 5 else 1);
        b.node(p, radius, k == i);
        if (!targets.add(.{
            .key = name.ptr,
            .action = "face",
            .label = name.ptr,
            .value = c.boolean(k == i),
            .rect = .{ .x = p.x - radius, .y = p.y - radius, .w = 2 * radius, .h = 2 * radius },
        })) return null;
    }
    b.node(center, radius * 0.6, false);
    return targets.output();
}

export fn ct_interact(raw: *ct.CT, _: V, _: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    if (c.matches(event, "phase", "down")) {
        const w = c.number(event, "width") / c.scale();
        const h = c.number(event, "height") / c.scale();
        const radius = @min(15, @min(w, h) * 0.07);
        for (0..walls.len) |i| {
            if (ct.Canvas.hitNode(ct.Canvas.point(c, event), marker(w, h, i), radius)) {
                c.put(out, "gesture", direction(c, i) orelse return null);
                break;
            }
        }
    } else if (c.matches(event, "phase", "up") and c.get(gesture, "wall") != null) {
        c.put(out, "position", gesture);
    }
    return out;
}
