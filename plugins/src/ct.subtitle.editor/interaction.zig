//! Pointer-down captures one handle or a stable range and the original
//! seconds per pixel. Never snap a click or re-pick during a drag.
const std = @import("std");
const ct = @import("cutrans");
const Grid = shift.Grid;
const caption = @import("timeline.zig");
const shift = @import("shift");
const V = ct.Value;
const Call = ct.Call;

const Edge = enum { start, end, body };
const Hit = struct { index: usize, edge: Edge };

fn pick(c: Call, rows: V, axis: ct.Canvas.Axis, x: f64) ?Hit {
    if (x < axis.start or x >= axis.end) return null;
    for (0..c.count(rows)) |i| {
        const row = c.at(rows, i);
        const area = caption.Handles.init(c, row, axis);
        if (x < area.left) break;
        if (x > area.right) continue;
        // The shared cut belongs to the following line. An unlinked
        // preceding end can be grabbed from just inside that line.
        if (x == area.right and i + 1 < c.count(rows) and c.number(c.at(rows, i + 1), "start") == c.number(row, "end")) continue;
        const edge: Edge = if (area.left >= axis.start and x <= area.body_left) .start else if (area.right <= axis.end and x >= area.body_right) .end else .body;
        return .{ .index = i, .edge = edge };
    }
    return null;
}

fn begin(c: Call, v: V, view: V, event: V, reply: V) V {
    const y = 1 - c.number(event, "y") / c.number(event, "height");
    const row: usize = @intFromBool(y < 0.1375);
    const bottom = caption.trackY(row);
    const plot = ct.Canvas.Plot.read(c, event) orelse return c.fail("未取得按下时的校对时间轴");
    if (plot.mapping != .linear) return c.fail("校对时间轴的映射无效");
    const axis = caption.pixelAxis(plot, c.scale());
    const span = plot.b - plot.a;
    const x = c.number(event, "x");
    if (y >= 0.26 and y < 0.46 and x >= axis.start and x < axis.end) return ct.Canvas.TimeRange.beginSeek(c, reply, axis.unmap(x));
    if (y < bottom or y > bottom + 0.08) return reply;
    const rows = c.get(v, if (row == 1) "suggestions" else "cues");
    const hit = pick(c, rows, axis, x) orelse return reply;
    const item = c.at(rows, hit.index);
    const selected = c.clone(view) orelse return null;
    c.put(selected, "cue", c.get(item, if (row == 1) "cue" else "$id"));
    _ = c.putText(selected, "through", "");
    const gesture = c.object() orelse return null;
    _ = c.putNumber(gesture, "grab", x);
    _ = c.putNumber(gesture, "step", span / (axis.end - axis.start));
    if (c.number(view, "snapBeats") != 0) c.put(gesture, "grid", view);
    if (hit.edge == .body) {
        if (row == 0) {
            var range = shift.Range{ .first = hit.index, .last = hit.index };
            if (shift.Range.from(c, rows, view)) |previous| {
                if (previous.contains(hit.index)) range = previous;
            }
            c.put(selected, "cue", c.get(c.at(rows, range.first), "$id"));
            if (range.last != range.first) c.put(selected, "through", c.get(c.at(rows, range.last), "$id"));
            c.put(gesture, "before", range.snapshot(c, rows) orelse return null);
            _ = c.putBool(gesture, "tail", c.matches(view, "snapPoint", "end"));
        }
    } else {
        var i = hit.index;
        var end = hit.edge == .end;
        const edge = c.number(item, if (end) "end" else "start");
        if (c.number(view, "joinEdges") != 0) {
            if (!end and i > 0 and c.number(c.at(rows, i - 1), "end") == edge) {
                i -= 1;
                end = true;
            }
            if (end and i + 1 < c.count(rows) and c.number(c.at(rows, i + 1), "start") == edge) {
                c.put(gesture, "joined", c.get(c.at(rows, i + 1), "$id"));
                c.put(selected, "cue", c.get(c.at(rows, i), if (row == 1) "cue" else "$id"));
                c.put(selected, "through", c.get(c.at(rows, i + 1), if (row == 1) "cue" else "$id"));
            }
        }
        c.put(gesture, "target", c.get(c.at(rows, i), "$id"));
        _ = c.putNumber(gesture, "edge", edge);
        _ = c.putBool(gesture, "end", end);
        _ = c.putBool(gesture, "proposal", row == 1);
    }
    c.put(reply, "view", selected);
    c.put(reply, "gesture", gesture);
    return reply;
}

fn trim(c: Call, v: V, gesture: V, at: f64, release: bool, reply: V) V {
    const id = c.get(gesture, "target") orelse return reply;
    const proposed = c.number(gesture, "proposal") != 0;
    const end = c.number(gesture, "end") != 0;
    const key: ct.String = if (proposed) "suggestions" else "cues";
    const lines = c.get(v, key);
    const i = c.index(lines, id) orelse return c.fail("选中的切点已不存在");
    const joined = c.get(gesture, "joined");
    if (joined != null and c.index(lines, joined) != i + 1) return c.fail("选中的切点已不存在");
    const line = c.at(lines, i);
    var lower: f64 = 0;
    var upper: f64 = 360000;
    if (end) {
        lower = c.number(line, "start") + 0.001;
        if (i + 1 < c.count(lines)) {
            const next = c.at(lines, i + 1);
            upper = if (joined != null) c.number(next, "end") - 0.001 else c.number(next, "start");
        }
    } else {
        if (i > 0) lower = c.number(c.at(lines, i - 1), "end");
        upper = c.number(line, "end") - 0.001;
    }
    const original = c.number(gesture, "edge");
    const time = if (at == original) original else std.math.clamp(at, @min(lower, original), @max(upper, original));
    const clear = !proposed and release and time != original;
    const field: ct.String = if (end) "end" else "start";
    if (!clear and time == c.number(line, field)) return reply;
    const next = c.clone(v) orelse return null;
    const changed = c.clone(lines) orelse return null;
    const update = c.clone(line) orelse return null;
    _ = c.putNumber(update, field, time);
    c.set(changed, i, update);
    if (joined != null) {
        const following = c.clone(c.at(lines, i + 1)) orelse return null;
        _ = c.putNumber(following, "start", time);
        c.set(changed, i + 1, following);
    }
    c.put(next, key, changed);
    if (clear and !shift.retire(c, v, next, i, i + @as(usize, if (joined != null) 2 else 1))) return null;
    c.put(reply, "values", next);
    return reply;
}

pub fn interact(c: Call, v: V, view: V, event: V, previous: V) V {
    const reply = c.object() orelse return null;
    const down = c.matches(event, "phase", "down");
    var gesture = previous;
    if (c.number(view, "timeline") == 0) {
        if (down) {
            gesture = c.object() orelse return null;
            c.put(gesture, "bottom", c.get(v, "bottom"));
            c.put(reply, "gesture", gesture);
        }
        var bottom = std.math.clamp(1 - c.number(event, "y") / c.number(event, "height"), 0, 0.9);
        const original = c.number(gesture, "bottom");
        if (@abs(bottom - original) < 1e-12) bottom = original;
        if (bottom != c.number(v, "bottom")) {
            const next = c.clone(v) orelse return null;
            _ = c.putNumber(next, "bottom", bottom);
            c.put(reply, "values", next);
        }
        return reply;
    }
    if (down) return begin(c, v, view, event, reply);
    const before = c.get(gesture, "before");
    if (before == null and c.get(gesture, "target") == null) return ct.Canvas.TimeRange.endSeek(c, reply, event, gesture);
    const dx = c.number(event, "x") - c.number(gesture, "grab");
    const tail = before != null and c.number(gesture, "tail") != 0;
    const start = if (tail) c.number(c.at(before, c.count(before) - 1), "end") else if (before != null) c.number(c.at(before, 0), "start") else c.number(gesture, "edge");
    const delta = dx * c.number(gesture, "step");
    // Use millisecond increments when free-moving, full precision on a beat.
    const at = if (@abs(dx) < 0.5) start else if (c.get(gesture, "grid")) |saved| Grid.fromView(c, saved).nearest(start + delta) else start + @round(delta * 1000) / 1000;
    const release = c.matches(event, "phase", "up");
    if (before == null) return trim(c, v, gesture, at, release, reply);
    const next = shift.apply(c, v, before, if (tail) .{ .end = at } else .{ .start = at }, if (release) .release else .drag) orelse return null;
    c.put(reply, "values", next);
    return reply;
}
