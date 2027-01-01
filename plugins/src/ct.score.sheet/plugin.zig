const std = @import("std");
const ct = @import("cutrans");
const midi = @import("midi.zig");
const roll = @import("roll");
const V = ct.Value;

export fn ct_validate(raw: *ct.CT, v: V) V {
    const c: ct.Call = .{ .raw = raw };
    const tempos = c.get(v, "tempos");
    var prev: f64 = 0;
    for (0..c.count(tempos)) |i| {
        const beat = c.number(c.at(tempos, i), "beat");
        if (beat <= prev) return c.str("速度变化的起点须大于零并严格递增，零拍请改初始速度");
        prev = beat;
    }
    return null;
}

export fn ct_render(raw: *ct.CT, v: V) V {
    const c: ct.Call = .{ .raw = raw };
    const alloc = std.heap.c_allocator;
    const clock = roll.tempo.Clock.read(alloc, raw, v) catch return c.fail("无法生成速度图");
    defer clock.deinit(alloc);
    const input = c.get(v, "notes");
    const out = c.clone(v) orelse return c.fail("无法生成谱面");
    const notes = c.array() orelse return c.fail("无法生成谱面");
    for (0..c.count(input)) |i| {
        const o = c.clone(c.at(input, i)) orelse return c.fail("无法生成音符");
        const b = c.number(o, "beat");
        if (!c.putNumber(o, "on", clock.seconds(b)) or !c.putNumber(o, "off", clock.seconds(b + c.number(o, "duration")))) return c.fail("无法生成音符");
        c.append(notes, o);
    }
    c.put(out, "notes", notes);
    return out;
}

export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c: ct.Call = .{ .raw = raw };
    if (ct.equal(name, "importMidi")) return midi.read(c, v, args);
    if (ct.equal(name, "exportMidi")) return midi.write(c, v, args);
    return c.fail("未定义的谱面动作");
}

export fn ct_play(raw: *ct.CT, projection: V) V {
    return roll.draw(.{ .raw = raw }, projection, null);
}
