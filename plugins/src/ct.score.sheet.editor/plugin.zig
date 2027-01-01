const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const Call = ct.Call;
const roll = @import("roll");
const f = roll.f;

export fn ct_draw(raw: *ct.CT, values: V, settings: V) V {
    return roll.draw(.{ .raw = raw }, values, settings);
}

export fn ct_interact(raw: *ct.CT, values: V, settings: V, event: V, gesture: V) V {
    return interact(.{ .raw = raw }, values, settings, event, gesture);
}

fn select(c: Call, reply: V, settings: V, key: V) bool {
    const next = c.clone(settings) orelse return false;
    if (key == null) return false;
    c.put(next, "note", key);
    c.put(reply, "view", next);
    return true;
}

fn interact(c: Call, values: V, settings: V, event: V, stroke: V) V {
    const clock = roll.tempo.Clock.read(std.heap.c_allocator, c.raw, values) catch return c.fail("读不到速度变化");
    defer clock.deinit(std.heap.c_allocator);
    const r = roll.View.init(c, settings, clock);
    const down = c.matches(event, "phase", "down");
    const erase = c.matches(settings, "tool", "erase");
    const resize = c.matches(settings, "tool", "resize");
    const x = c.number(event, "x");
    const y = c.number(event, "y");
    const reply = c.object() orelse return c.fail("无法生成编辑结果");
    if (down and x < f(r.left)) return c.fail("请在音符网格内按下");
    if (down and y < f(r.top)) return ct.Canvas.TimeRange.beginSeek(c, reply, clock.seconds(r.axis().unmap(x)));
    if (!down and c.get(stroke, "seekTo") != null) return ct.Canvas.TimeRange.endSeek(c, reply, event, stroke);
    if ((erase and !down) or r.top >= r.h or r.left >= r.w) return reply;
    const row = @ceil((@floor(@max(0, y - f(r.top))) + 1) * f(r.rows) / f(r.h - r.top)) - 1;
    const pitch = f(r.low + r.rows - 1) - @min(f(r.rows - 1), row);
    const notes = c.get(values, "notes");
    const count = c.count(notes);
    var gesture = stroke;
    var changed: V = null;
    var target: ?usize = null;
    if (down) {
        target = r.hit(c, notes, x, pitch);
        if (target == null) {
            if (resize) return c.fail("请按住音符再拖动改变时值");
            if (erase) return reply;
            if (count >= roll.max_notes) return c.fail("音符数已达上限");
        }
        if (!erase) {
            gesture = c.object() orelse return c.fail("无法记录按下的音符");
            if (!c.putNumber(gesture, "x", x)) return null;
            const original = if (target) |i| c.at(notes, i) else null;
            if (original != null) {
                const key = c.get(original, "$id");
                if (!select(c, reply, settings, key)) return c.fail("无法选中音符");
                c.put(gesture, "note", key);
                if (resize and !c.putNumber(gesture, "duration", c.number(original, "duration"))) return null;
            } else if (!c.putBool(gesture, "added", true)) return null;
            const start = if (original != null) c.number(original, "beat") else std.math.clamp(r.snap(r.axis().unmap(x)), 0, 1000000);
            if (!c.putNumber(gesture, "beat", start)) return null;
            c.put(reply, "gesture", gesture);
            if (original != null) return reply;
        }
    } else {
        var key = c.get(gesture, "note");
        if (key == null and c.get(gesture, "added") != null and count != 0) {
            // The host has assigned an identity to this gesture's draft.
            key = c.get(c.at(notes, count - 1), "$id");
            gesture = c.clone(gesture) orelse return c.fail("无法选中新音符");
            if (!select(c, reply, settings, key)) return c.fail("无法选中新音符");
            c.put(gesture, "note", key);
            c.put(reply, "gesture", gesture);
        }
        const n = c.byKey(notes, c.text(key) orelse return c.fail("按下的音符已不存在")) orelse return c.fail("按下的音符已不存在");
        // Keep the original grab offset, even if the note starts off screen.
        const dx = x - c.number(gesture, "x");
        const delta = if (@abs(dx) < 3 * c.scale()) 0 else dx * r.span / f(r.w - r.left);
        const beat = c.number(gesture, "beat");
        if (resize) {
            const length = c.number(gesture, "duration");
            const duration = if (delta == 0) length else std.math.clamp(r.snap(beat + length + delta) - beat, 1 / f(r.grid), 1000000);
            if (duration == c.number(n, "duration")) return reply;
            changed = c.clone(n) orelse return c.fail("无法修改音符");
            if (!c.putNumber(changed, "duration", duration)) return null;
        } else {
            const start = if (delta == 0) beat else std.math.clamp(r.snap(beat + delta), 0, 1000000);
            if (start == c.number(n, "beat") and pitch == c.number(n, "pitch")) return reply;
            changed = c.clone(n) orelse return c.fail("无法修改音符");
            if (!c.putNumber(changed, "beat", start) or !c.putNumber(changed, "pitch", pitch)) return null;
        }
    }
    const out = c.clone(values) orelse return c.fail("无法修改谱面");
    const next = (if (erase) c.array() else c.clone(notes)) orelse return c.fail("无法修改谱面");
    if (erase) {
        for (0..count) |i| if (i != target) {
            c.append(next, c.at(notes, i));
        };
    } else if (down) {
        const n = roll.note(c, c.number(gesture, "beat"), c.number(settings, "length"), pitch, c.number(settings, "velocity"), c.number(settings, "channel")) orelse return c.fail("无法添加音符");
        c.append(next, n);
    } else c.setByKey(next, c.text(c.get(changed, "$id")) orelse return null, changed);
    c.put(out, "notes", next);
    c.put(reply, "values", out);
    return reply;
}
