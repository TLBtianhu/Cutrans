//! An analysis is also a score. Its pickup uses a separate tempo so the
//! first detected beat lands on a whole beat without shifting the audio.
const std = @import("std");
const ct = @import("cutrans");
const hearing = @import("hearing");
const Clock = @import("beat").Clock;
const V = ct.Value;
const Call = ct.Call;
fn f(i: anytype) f64 {
    return @floatFromInt(i);
}
fn fine(x: f64, step: f64) f64 {
    return @round(x / step) * step;
}
export fn ct_render(raw: *ct.CT, v: V) V {
    const c = Call{ .raw = raw };
    const k = Clock.read(c, v);
    const out = c.object() orelse return null;
    const tempos = c.array() orelse return null;
    const notes = c.array() orelse return null;
    const list = c.get(v, "notes");
    const snap = c.number(v, "snap");
    const shift = c.number(v, "transpose");
    _ = c.putNumber(out, "bpm", k.lead);
    if (k.whole != 0) {
        const t = c.object() orelse return null;
        _ = c.putNumber(t, "beat", k.whole);
        _ = c.putNumber(t, "bpm", k.bpm);
        c.append(tempos, t);
    }
    for (0..c.count(list)) |i| {
        const n = c.at(list, i);
        const row = c.object() orelse return null;
        const start = c.number(n, "start");
        var a = k.beat(start);
        var b = k.beat(start + c.number(n, "duration"));
        if (snap > 0) {
            a = @round(a * snap) / snap;
            b = @max(a + 1 / snap, @round(b * snap) / snap);
        }
        c.put(row, "$id", c.get(n, "$id"));
        _ = c.putNumber(row, "beat", a);
        _ = c.putNumber(row, "duration", @max(1e-4, b - a));
        _ = c.putNumber(row, "pitch", std.math.clamp(@round(c.number(n, "pitch") + shift), 0, 127));
        _ = c.putNumber(row, "velocity", std.math.clamp(@round(127 * c.number(n, "strength")), 1, 127));
        _ = c.putNumber(row, "channel", 1);
        _ = c.putNumber(row, "on", k.time(a));
        _ = c.putNumber(row, "off", k.time(@max(a + 1e-4, b)));
        c.append(notes, row);
    }
    c.put(out, "tempos", tempos);
    c.put(out, "notes", notes);
    return out;
}

fn rows(c: Call, list: V, begin: f64, extra: ct.String) V {
    const out = c.array() orelse return null;
    for (0..c.count(list)) |i| {
        const n = c.at(list, i);
        const row = c.object() orelse return null;
        _ = c.putNumber(row, "start", fine(begin + c.number(n, "time"), 0.001));
        _ = c.putNumber(row, "duration", @max(0.001, fine(c.number(n, "duration"), 0.001)));
        _ = c.putNumber(row, extra, fine(c.number(n, extra), 0.01));
        if (c.get(n, "strength")) |s| _ = c.putNumber(row, "strength", @min(1, fine(c.scalar(s), 0.01)));
        c.append(out, row);
    }
    return out;
}
fn measure(c: Call, v: V) V {
    if (c.number(v, "low") >= c.number(v, "high")) return c.fail("最低音要低于最高音");
    if (c.number(v, "slow") >= c.number(v, "fast")) return c.fail("最慢的速度要小于最快的速度");
    const study = hearing.study(c) orelse return c.fail("缺少听音引擎 ct.listen");
    const begin = c.number(v, "start");
    var sound: hearing.Samples = .{};
    defer sound.deinit();
    if (hearing.read(c, @intFromFloat(c.number(v, "source")), begin, c.number(v, "end"), .stereo, &sound)) |msg| return c.fail(msg);
    const options = hearing.Options{
        .low_hz = @floatCast(c.number(v, "low")),
        .high_hz = @floatCast(c.number(v, "high")),
        .gate_db = @floatCast(c.number(v, "gate")),
        .slow_bpm = @floatCast(c.number(v, "slow")),
        .fast_bpm = @floatCast(c.number(v, "fast")),
        .shortest = @floatCast(c.number(v, "shortest")),
        .sure = @floatCast(c.number(v, "sure")),
    };
    const r = study.invoke(hearing.Study, .{ sound.list.items.ptr, sound.list.items.len / 2, &options }) orelse return null;
    const id = c.store("分析曲线.ctdata", c.get(r, "overview"));
    if (id == 0) return null;
    const out = c.clone(v) orelse return null;
    _ = c.putNumber(out, "overview", f(id));
    _ = c.putNumber(out, "begin", begin);
    const bpm = c.number(r, "bpm");
    if (bpm > 0) {
        _ = c.putNumber(out, "bpm", fine(bpm, 0.01));
        _ = c.putNumber(out, "first", fine(begin + c.number(r, "first"), 0.001));
    }
    inline for (.{ "steady", "key" }) |k| _ = c.putNumber(out, k, c.number(r, k));
    inline for (.{ "loudness", "peak" }) |k| _ = c.putNumber(out, k, fine(c.number(r, k), 0.1));
    c.put(out, "notes", rows(c, c.get(r, "notes"), begin, "pitch") orelse return null);
    c.put(out, "chords", rows(c, c.get(r, "chords"), begin, "chord") orelse return null);
    return out;
}
export fn ct_action(raw: *ct.CT, name: ct.String, v: V, _: V) V {
    const c = Call{ .raw = raw };
    if (ct.equal(name, "measure")) return measure(c, v);
    const scale: f64 = if (ct.equal(name, "half")) 0.5 else 2;
    const out = c.clone(v) orelse return null;
    _ = c.putNumber(out, "bpm", std.math.clamp(c.number(v, "bpm") * scale, 20, 400));
    return out;
}
