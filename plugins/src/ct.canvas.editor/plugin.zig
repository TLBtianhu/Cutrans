const std = @import("std");
const ct = @import("cutrans");
const L = ct.Layers;
const V = ct.Value;
const raster = @import("raster");
const visibility = @import("visibility");

export fn ct_draw(raw: *ct.CT, _: V, view: V) V {
    const c: ct.Call = .{ .raw = raw };
    const projection = visibility.layers(c, view, c.preview()) orelse return null;
    return L.editorFrame(c, L.picture(c, projection), c.number(view, "paper") != 0, null);
}

fn samplePoint(c: ct.Call, event: V) ?ct.Region {
    const area = ct.Region.parse(c, c.request()) orelse return null;
    const point: ct.Region = .{ .x = @intFromFloat(c.number(event, "x")), .y = @intFromFloat(c.number(event, "y")), .width = 1, .height = 1 };
    if (point.x < area.x or point.y < area.y or point.x >= area.x + area.width or point.y >= area.y + area.height) return null;
    return point;
}

// One pixel before the checkerboard. Merge in drawing order. A dependency
// supplies clipping alpha but cannot win a hit or tint the picked colour.
fn pick(c: ct.Call, v: V, view: V, event: V, reply: V, select: bool) V {
    const point = samplePoint(c, event) orelse return reply;
    const request = L.request(c, c.get(c.request(), "layerKeys"), point) orelse return null;
    const projection = visibility.layers(c, view, raster.project(c, v, request)) orelse return null;
    const rows = c.get(projection, "layers");
    var pixel: [4]u8 = @splat(0);
    var previous = [1]u8{0};
    var hit: V = null;
    for (0..c.count(rows)) |i| {
        const row = c.at(rows, i);
        const style = L.style(c, row) orelse return c.fail("图层混合参数无效");
        const data = L.data(c, row, 1) orelse return c.fail("图层像素或遮罩长度无效");
        if (!L.merge(&pixel, &previous, data, style)) return c.fail("图层混合失败");
        if (style.dependency == 0 and previous[0] != 0) hit = c.get(row, "$id");
    }
    if (hit == null) return reply;
    const next = c.clone(view) orelse return null;
    if (select) {
        c.put(next, "layer", hit);
    } else {
        var buf: [8]u8 = undefined;
        const hex = std.fmt.bufPrintSentinel(&buf, "#{X:0>2}{X:0>2}{X:0>2}", .{ pixel[0], pixel[1], pixel[2] }, 0) catch unreachable;
        if (!c.putText(next, "color", hex)) return null;
    }
    c.put(reply, "view", next);
    return reply;
}

fn canPaint(c: ct.Call, view: V, layer: V) bool {
    const key = c.get(layer, "$id");
    if (!visibility.shown(c, view, key)) return false;
    // A request for a subset can still include unrequested clipping rows.
    const keys = c.get(c.request(), "layerKeys");
    if (c.count(keys) == 0) return true;
    const id = c.slice(key) orelse return false;
    for (0..c.count(keys)) |i| {
        if (ct.equal(c.text(c.at(keys, i)) orelse continue, id)) return true;
    }
    return false;
}

export fn ct_interact(raw: *ct.CT, v: V, view: V, event: V, gesture: V) V {
    const c: ct.Call = .{ .raw = raw };
    const reply = c.object() orelse return null;
    const down = c.matches(event, "phase", "down");
    if (c.matches(view, "tool", "select")) return if (down) pick(c, v, view, event, reply, true) else reply;
    if (c.matches(view, "tool", "pick")) return pick(c, v, view, event, reply, false);
    if (samplePoint(c, event) == null) return if (down) c.fail("请在当前取样区域内落笔") else reply;
    if (down and raster.color(c, view) == null) return c.fail("画笔颜色应为 #RRGGBB，例如 #E75B42");
    const rows = c.get(v, "layers");
    const selected = c.text(c.get(if (down) view else gesture, "layer")) orelse return c.fail("目标图层不存在，请新建或更换图层");
    const layer = (if (selected[0] != 0) c.byKey(rows, selected) else if (down and c.count(rows) > 0) c.at(rows, c.count(rows) - 1) else null) orelse return c.fail("目标图层不存在，请新建或更换图层");
    if (c.number(layer, "locked") != 0) return c.fail("目标图层已锁定");
    if (c.number(layer, "visible") == 0 or c.number(layer, "opacity") == 0) return c.fail("目标图层已关闭作品输出或不透明度为零");
    if (!canPaint(c, view, layer)) return c.fail("目标图层在本视图中不可见，请更换落笔图层或检查隐藏和独显设置");
    const x = c.number(event, "x") / c.number(event, "width") - c.number(layer, "x");
    const y = c.number(event, "y") / c.number(event, "height") - c.number(layer, "y");
    const original = c.get(layer, "strokes");
    const count = c.count(original);
    var stroke: V = undefined;
    var points: V = undefined;
    if (down) {
        const anchor = c.object() orelse return null;
        c.put(anchor, "layer", c.get(layer, "$id"));
        c.put(reply, "gesture", anchor);
        stroke = c.object() orelse return null;
        points = c.array() orelse return null;
        inline for (.{ "color", "size", "opacity" }) |field| c.put(stroke, field, c.get(view, field));
        c.put(stroke, "mode", c.get(view, "tool"));
    } else {
        if (count == 0) return c.fail("按下时的笔画已失效");
        const current = c.at(original, count - 1);
        const path = c.get(current, "points");
        if (c.count(path) > 0) {
            const prev = c.at(path, c.count(path) - 1);
            if (x == c.number(prev, "x") and y == c.number(prev, "y") and (c.matches(event, "phase", "up") or c.number(prev, "pressure") == c.number(event, "pressure"))) return reply;
        }
        stroke = c.clone(current) orelse return null;
        points = c.clone(path) orelse return null;
    }
    const out = c.clone(v) orelse return null;
    const point = c.object() orelse return null;
    const layers = c.clone(rows) orelse return null;
    const next = c.clone(layer) orelse return null;
    const strokes = c.clone(original) orelse return null;
    if (!c.putNumber(point, "x", x) or !c.putNumber(point, "y", y)) return null;
    c.put(point, "pressure", c.get(event, "pressure"));
    c.append(points, point);
    c.put(stroke, "points", points);
    if (down) c.append(strokes, stroke) else c.set(strokes, count - 1, stroke);
    c.put(next, "strokes", strokes);
    c.setByKey(layers, c.text(c.get(layer, "$id")) orelse return null, next);
    c.put(out, "layers", layers);
    c.put(reply, "values", out);
    return reply;
}
