const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const Call = ct.Call;
const Board = @import("board");
const Canvas = ct.Canvas;
const Clock = @import("beat").Clock;
const hearing = @import("hearing");

fn f(i: anytype) f64 {
    return @floatFromInt(i);
}

fn chordName(i: usize, buf: []u8, key: bool) []const u8 {
    const names = [_][]const u8{ "C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B" };
    const suffix: []const u8 = if (key) (if (i < 12) " 大调" else " 小调") else (if (i < 12) "" else "m");
    return std.fmt.bufPrint(buf, "{s}{s}", .{ names[i % 12], suffix }) catch "";
}
export fn ct_interact(raw: *ct.CT, _: V, view: V, event: V, gesture: V) V {
    const c = Call{ .raw = raw };
    const reply = c.object() orelse return null;
    if (!c.matches(event, "phase", "down")) return Canvas.TimeRange.endSeek(c, reply, event, gesture);
    const range = Canvas.TimeRange.read(c, c.get(view, "range"));
    const axis = range.axis(.{ .w = c.number(event, "width") });
    return Canvas.TimeRange.beginSeek(c, reply, axis.unmap(c.number(event, "x")));
}

export fn ct_draw(raw: *ct.CT, v: V, view: V) V {
    const c = Call{ .raw = raw };
    const b = Board.open(c) orelse return c.fail("无法创建分析图");
    defer b.deinit();
    const cv = b.canvas;
    const ink = cv.ink;
    const range = Canvas.TimeRange.read(c, c.get(view, "range"));
    const span = range.span;
    const from = range.first;
    const now = c.number(c.request(), "t");
    const k = Clock.read(c, v);
    const seconds = range.axis(cv.bounds());
    const wide = cv.w / span;
    const wave_h = @max(34, (cv.h - 62) * 0.27);
    const top = 58 + wave_h + 6;
    const tall = cv.h - top - 4;
    const id: u64 = @intFromFloat(c.number(v, "overview"));
    const bytes = if (id > 0) c.data(c.asset(id)) orelse &.{} else &.{};
    const count = bytes.len / @sizeOf(hearing.Cell);
    if (count == 0) {
        // The ruler is usable even before a tempo has been measured.
        const marks = @max(1, @floor(cv.w / 120));
        var i: f64 = 0;
        while (i < marks) : (i += 1) {
            const t = from + span * i / marks;
            const x = seconds.map(t);
            cv.tick(.{ .x = 0, .y = 28, .w = cv.w, .h = 19 }, x, true);
            var label: [40]u8 = undefined;
            _ = b.text(x + 4, 34, cv.w / marks - 8, 10, ink.muted, std.fmt.bufPrint(&label, "{d:.5} s", .{t}) catch "");
        }
        b.box(seconds.map(now) - 0.75, 28, 1.5, 19, ink.trace, 0.95);
        _ = b.text(18, cv.h / 2 - 10, cv.w - 36, 14, ink.warning, "还没有分析");
        _ = b.text(18, cv.h / 2 + 12, cv.w - 36, 12, ink.muted, "选好声音，点「开始分析」。");
        _ = b.text(18, cv.h / 2 + 32, cv.w - 36, 12, ink.muted, "速度、调、和弦、旋律和响度会画在这里。");
        return cv.image;
    }
    const cells = std.mem.bytesAsSlice(hearing.Cell, bytes[0 .. count * @sizeOf(hearing.Cell)]);
    var buf: [160]u8 = undefined;
    const bpm = if (c.number(v, "steady") > 0) std.fmt.bufPrint(&buf, "{d:.2} BPM", .{k.bpm}) catch "" else "没有稳定节拍";
    var x = 12 + b.text(12, 14, cv.w * 0.3, 13, ink.warning, bpm) + 18;
    const key = c.number(v, "key");
    if (key >= 0) x += b.text(x, 14, cv.w * 0.2, 13, ink.accent, chordName(@intFromFloat(key), &buf, true)) + 18;
    _ = b.text(x, 14, cv.w - x - 46, 11.5, ink.muted, std.fmt.bufPrint(&buf, "响度 {d:.1} LUFS   真峰值 {d:.1} dBTP", .{ c.number(v, "loudness"), c.number(v, "peak") }) catch "");
    const beat_width = 60 / k.bpm * wide;
    var next: f64 = 0;
    const stride: f64 = if (beat_width >= 5) 1 else 4 * @max(1, @ceil(5 / (4 * beat_width)));
    var beat = k.whole + @ceil((k.beat(from) - k.whole) / stride) * stride;
    while (k.time(beat) < from + span) : (beat += stride) {
        const px = seconds.map(k.time(beat));
        const bar = @mod(beat - k.whole + 4000, 4) == 0;
        if (!bar and beat_width < 5) continue;
        cv.tick(.{ .x = 0, .y = 28, .w = cv.w, .h = cv.h - 28 }, px, bar);
        if (bar and beat_width * 4 > 30) {
            const s = std.fmt.bufPrint(&buf, "{d}", .{@as(i64, @intFromFloat(@floor((beat - k.whole) / 4) + 1))}) catch "";
            if (Canvas.labelFit(&next, cv.w, px + 3, f(s.len) * 6, 4)) _ = b.text(px + 3, 34, 40, 9.5, ink.muted, s);
        }
    }
    const chords = c.get(v, "chords");
    for (0..c.count(chords)) |i| {
        const n = c.at(chords, i);
        const a = seconds.map(c.number(n, "start"));
        const w = c.number(n, "duration") * wide;
        if (a + w < 0 or a > cv.w) continue;
        const chord: usize = @intFromFloat(c.number(n, "chord"));
        cv.note(.{ .x = a + 1, .y = 41, .w = w - 2, .h = 14 }, if (chord < 12) ink.accent else ink.warning, 1, false);
        const left = @max(a, 0);
        _ = b.text(left + 5, 48.5, a + w - left - 8, 10.5, ink.onAccent, chordName(chord, &buf, false));
    }
    const begin = c.number(v, "begin");
    const middle = 58 + wave_h / 2;
    var loud: f64 = 0.05;
    for (cells) |cell| loud = @max(loud, -cell.low, cell.high);
    var low: f64 = 127;
    var high: f64 = 0;
    const notes = c.get(v, "notes");
    for (0..c.count(notes)) |i| {
        const p = c.number(c.at(notes, i), "pitch");
        low = @min(low, p);
        high = @max(high, p);
    }
    if (low > high) {
        low = 55;
        high = 67;
    }
    low = @floor(low) - 3;
    high = @ceil(high) + 3;
    const row = tall / (high - low);
    const pitches = Canvas.Axis{ .a = low, .b = high, .start = top + tall, .end = top };
    var pitch = low;
    while (pitch < high) : (pitch += 1) {
        const black = (@as(u16, 0x54a) >> @intFromFloat(@mod(pitch + 1200, 12))) & 1 != 0;
        b.box(0, pitches.map(pitch + 0.5), cv.w, row, if (black) ink.stripe else ink.lane, 1);
        if (@mod(pitch, 12) == 0) {
            b.box(0, pitches.map(pitch - 0.5) - 0.5, cv.w, 1, ink.line, 1);
            _ = b.text(4, pitches.map(pitch), 30, 9.5, ink.muted, std.fmt.bufPrint(&buf, "C{d}", .{@as(i32, @intFromFloat(pitch / 12)) - 1}) catch "");
        }
    }
    // Each display column covers at least one analysis cell.
    const step = 1 / cv.k;
    var px: f64 = 0;
    while (px < cv.w) : (px += step) {
        const a = (from + px / wide - begin) * 100;
        const z = a + 100 * step / wide;
        if (z < 0 or a >= f(count)) continue;
        const first: usize = @intFromFloat(@max(0, a));
        var lo: f32 = 0;
        var hi: f32 = 0;
        var rms: f32 = 0;
        var i = first;
        while (i < count and (f(i) < z or i == first)) : (i += 1) {
            lo = @min(lo, cells[i].low);
            hi = @max(hi, cells[i].high);
            rms = @max(rms, cells[i].rms);
        }
        b.box(px, middle - hi / loud * wave_h / 2, step, @max(step, (hi - lo) / loud * wave_h / 2), ink.major, 0.8);
        b.box(px, middle - rms / loud * wave_h / 2, step, rms / loud * wave_h, ink.accent, 0.75);
    }
    for (0..c.count(notes)) |i| {
        const n = c.at(notes, i);
        const t = c.number(n, "start");
        const a = seconds.map(t);
        const w = c.number(n, "duration") * wide;
        if (a + w < 0 or a > cv.w) continue;
        const active = now >= t and now < t + c.number(n, "duration");
        cv.note(.{ .x = a + 0.5, .y = pitches.map(@round(c.number(n, "pitch")) + 0.5) + 0.5, .w = @max(2, w - 1), .h = row - 1 }, if (active) ink.warning else ink.accent, 0.35 + 0.5 * c.number(n, "strength"), false);
    }
    var path = b.path(ink.trace, 1, 1.4);
    const until: usize = @intFromFloat(@min(f(count), @max(0, (from + span - begin) * 100 + 1)));
    const least = c.number(v, "sure");
    var before: f64 = 0;
    const skip: usize = @intFromFloat(@max(1, span * 100 / cv.w / 2));
    var i: usize = @intFromFloat(@max(0, (from - begin) * 100));
    while (i < until) : (i += skip) {
        const cell = cells[i];
        const good = cell.midi > low and cell.midi < high and cell.sure >= least;
        if (!good or @abs(cell.midi - before) > 4) path.finish();
        if (!good) continue;
        path.point(seconds.map(begin + f(i) / 100), pitches.map(cell.midi));
        before = cell.midi;
    }
    path.finish();
    b.box(seconds.map(now) - 0.75, 28, 1.5, cv.h, ink.trace, 0.95);
    return cv.image;
}
