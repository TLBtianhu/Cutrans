//! Lyrics and pitch share the beat axis. Hit testing uses the same page and
//! logical point system as drawing, including at non-integral display scales.
const std = @import("std");
const ct = @import("cutrans");
const voice = @import("voice");
const Clock = @import("tempo").Clock;
const Board = @import("board");
const heap = std.heap.c_allocator;
const Call = ct.Call;
const V = ct.Value;
const Canvas = ct.Canvas;
const keys = 40;
const beats_top = 20;
const ruler = 42;
const missing = "缺少歌声引擎 ct.singing.voice";
fn f(n: anytype) f64 {
    return @floatFromInt(n);
}
// The engine has already resolved this take. In particular, a rest, a
// covered note or a continuation does not need its own recording.
const Recording = enum {
    ok,
    missing_alias,
    unmatched_lyric,

    fn check(c: Call, note: V, n: voice.Sung, bank: bool) Recording {
        if (!bank or n.state != 2) return .ok;
        return if (c.matches(note, "alias", "")) .unmatched_lyric else .missing_alias;
    }

    fn hint(self: Recording) [:0]const u8 {
        return switch (self) {
            .ok => "歌词",
            .missing_alias => "当前声库缺少指定录音，清空后按歌词匹配",
            .unmatched_lyric => "没有匹配的录音，请检查歌词或指定录音",
        };
    }
};

// Reserve label space only. Selecting a note never moves the grid or the
// hit boxes. A warning and the inspector row number outrank extra detail.
fn selection(b: Board, c: Call, note: V, index: usize, n: voice.Sung, bank: bool) f64 {
    const size = 11;
    const baseline = beats_top / 2 + size * 0.36;
    const ink = b.canvas.ink;
    const recording = Recording.check(c, note, n, bank);
    const warning: []const []const u8 = switch (recording) {
        .missing_alias => &.{ recording.hint(), "缺少指定录音，可清空", "缺少指定录音", "缺录音" },
        .unmatched_lyric => &.{ recording.hint(), "找不到录音，请检查歌词", "请检查歌词", "缺录音" },
        .ok => &.{},
    };
    var right = b.canvas.w - 6;
    if (Board.Line.choose(null, warning, size, right - keys - 33)) |line| {
        defer line.deinit();
        right -= line.width;
        line.draw(b.context, right, baseline, ink.@"error", 1, 0);
        right -= 10;
    }
    const room = right - keys - 23;
    var buf: [80]u8 = undefined;
    const number = std.fmt.bufPrint(&buf, "#{d}", .{index + 1}) catch return right;
    const row = Board.Line.choose(null, &.{number}, size, room) orelse return right;
    defer row.deinit();
    const lyric = if (n.state == 1) "休止" else c.slice(c.get(note, "lyric")) orelse "";
    const word = Board.Line.fit(null, lyric, size, @min(78, room - row.width - 5));
    defer if (word) |line| line.deinit();
    const word_width = if (word) |line| line.width + 5 else 0;
    const width = row.width + word_width;
    const details = room - width - 10;
    const beat = @round(c.number(note, "beat") * 1000) / 1000;
    const onset = std.fmt.bufPrint(&buf, "起点 {d} 拍", .{beat}) catch return right;
    var full: [96]u8 = undefined;
    const timing = std.fmt.bufPrint(&full, "{s} · {d:.3} s", .{ onset, n.start }) catch return right;
    const note_info = if (n.state == 0)
        Board.Line.choose(null, &.{ "同拍被覆盖", "被覆盖" }, size, details)
    else
        Board.Line.choose(null, &.{ timing, onset }, size, details);
    if (note_info) |line| {
        defer line.deinit();
        right -= line.width;
        line.draw(b.context, right, baseline, if (n.state == 0) ink.warning else ink.muted, 1, 0);
        right -= 10;
    }
    const alias = c.slice(c.get(note, "alias")) orelse "";
    if (n.state > 1 and alias.len != 0 and right - keys - width > 98) {
        const name = Board.Line.fit(null, alias, size, @min(98, right - keys - width - 75));
        if (name) |line| {
            defer line.deinit();
            right -= line.width + 26;
            _ = b.text(right, beats_top / 2, 25, size, ink.muted, "指定");
            line.draw(b.context, right + 26, baseline, ink.text, 1, 0);
            right -= 10;
        }
    }
    const x = right - width;
    row.draw(b.context, x, baseline, ink.selected, 1, 0);
    if (word) |line| line.draw(b.context, x + row.width + 5, baseline, ink.text, 1, 0);
    return x - 6;
}

const Roll = struct {
    w: f64,
    h: f64,
    start: f64,
    span: f64,
    low: f64,
    rows: f64,
    grid: f64,
    fn read(c: Call, clock: Clock, view: V) Roll {
        const beats = clock.visible(c, view);
        return .{ .w = c.number(c.request(), "width") / c.scale(), .h = c.number(c.request(), "height") / c.scale(), .start = beats.first, .span = beats.span, .low = c.number(view, "lowPitch"), .rows = c.number(view, "rows"), .grid = c.number(view, "grid") };
    }
    fn beatAxis(r: Roll) Canvas.Axis {
        return .{ .a = r.start, .b = r.start + r.span, .start = keys, .end = r.w };
    }
    fn pitchAxis(r: Roll) Canvas.Axis {
        return .{ .a = r.low - 0.5, .b = r.low + r.rows - 0.5, .start = r.h, .end = ruler };
    }
    fn across(r: Roll, beat: f64) f64 {
        return r.beatAxis().map(beat);
    }
    fn up(r: Roll, pitch: f64) f64 {
        return r.pitchAxis().map(pitch);
    }
    fn tall(r: Roll) f64 {
        return (r.h - ruler) / r.rows;
    }
    fn area(r: Roll) Canvas.Rect {
        return .{ .x = keys, .y = ruler, .w = r.w - keys, .h = r.h - ruler };
    }
    // The lyric follows the effective singing slot, which may end well
    // before the written note. Drawing, automation and clicks share this box.
    fn lyricRect(r: Roll, clock: Clock, n: voice.Sung) ?Canvas.Rect {
        if (n.state == 0) return null;
        const x = @max(keys, r.across(clock.beats(n.start)));
        const end = @min(r.w, r.across(clock.beats(n.end)));
        if (end <= x) return null;
        return .{ .x = x, .y = beats_top, .w = end - x, .h = ruler - beats_top };
    }

    fn noteRect(r: Roll, c: Call, note: V) Canvas.Rect {
        const beat = c.number(note, "beat");
        const x = r.across(beat);
        return .{ .x = x, .y = r.up(c.number(note, "pitch")) - r.tall() / 2, .w = r.across(beat + c.number(note, "duration")) - x, .h = r.tall() };
    }

    fn drawNote(r: Roll, c: Call, b: Board, clock: Clock, note: V, n: voice.Sung, bank: bool, selected: bool) void {
        const rect = r.noteRect(c, note);
        if (rect.x + rect.w <= keys or rect.x >= r.w or rect.y + rect.h <= ruler or rect.y >= r.h) return;
        const now = c.number(c.request(), "t");
        const active = n.state == 3 and now >= n.start and now < n.end;
        const ink = b.canvas.ink;
        const color = if (n.state <= 1) ink.disabled else if (bank and n.state == 2) ink.@"error" else if (active) ink.warning else ink.accent;
        const faint = if (n.state <= 1) 0.45 else 0.35 + 0.6 * @min(1, c.number(note, "level"));
        if (n.state == 3 and n.lead > 0) {
            const lead = r.across(clock.beats(n.start - n.lead));
            b.box(lead, rect.y + rect.h * 0.62, rect.x - lead, rect.h * 0.3, ink.warning, 0.55);
        }
        // A very short note must not grow into the next note's hit area.
        const dx = @min(0.5, rect.w * 0.1);
        const dy = @min(0.5, rect.h * 0.1);
        b.canvas.note(.{ .x = rect.x + dx, .y = rect.y + dy, .w = rect.w - 2 * dx, .h = rect.h - 2 * dy }, color, faint, selected);
    }

    fn gridLines(r: Roll, b: Board, label_end: f64) void {
        const ink = b.canvas.ink;
        const row = r.tall();
        var buf: [32]u8 = undefined;
        for (0..@intFromFloat(r.rows)) |i| {
            const pitch = r.low + f(i);
            const key: u4 = @intFromFloat(@mod(pitch, 12));
            const black = (@as(u16, 0x54a) >> key) & 1 != 0;
            const y = r.up(pitch) - row / 2;
            b.box(keys, y, r.w - keys, row, if (black) ink.stripe else ink.lane, 1);
            if (key == 0 or key == 5) b.box(keys, y + row - 0.5, r.w - keys, 0.5, ink.line, if (key == 0) 1 else 0.5);
            b.box(0, y, keys - 2, row - 0.5, if (black) ink.major else ink.key, 1);
            if (key == 0) _ = b.text(6, y + row / 2, keys - 8, @min(10, row * 0.95), ink.keyText, std.fmt.bufPrint(&buf, "C{d}", .{@as(i32, @intFromFloat(pitch / 12)) - 1}) catch "");
        }
        const unit = (r.w - keys) / r.span;
        var next: f64 = keys;
        const stride = @import("tempo").tickStride(unit, r.grid);
        var g = @ceil(r.start * r.grid / stride) * stride;
        while (g <= (r.start + r.span) * r.grid) : (g += stride) {
            const beat = g / r.grid;
            const x = r.across(beat);
            const whole = @mod(g, r.grid) == 0;
            const bar = whole and @mod(beat, 4) == 0;
            if (!whole and unit / r.grid < 5) continue;
            b.canvas.tickAt(r.area(), r.beatAxis(), beat, .x, bar);
            if (whole and ((bar and unit * 4 > 34) or unit > 40)) {
                const n: i64 = @intFromFloat(beat);
                const number = @divFloor(n, 4) + 1;
                const name = if (bar) std.fmt.bufPrint(&buf, "{d}", .{number}) catch "" else std.fmt.bufPrint(&buf, "{d}.{d}", .{ number, @mod(n, 4) + 1 }) catch "";
                if (Canvas.labelFit(&next, label_end, x + 4, f(name.len) * 7, 4))
                    _ = b.text(x + 4, beats_top / 2, 60, if (bar) 11 else 9.5, if (bar) ink.text else ink.muted, name);
            }
        }
    }
};

pub fn draw(c: Call, v: V, view: V) V {
    const clock = Clock.read(heap, c.raw, v) catch return c.fail("读不到速度变化");
    defer clock.deinit(heap);
    const r = Roll.read(c, clock, view);
    const when = voice.entry(c, "notes") orelse return c.fail(missing);
    const line = voice.entry(c, "pitch") orelse return c.fail(missing);
    const b = Board.open(c) orelse return c.fail("无法创建卷帘画面");
    defer b.deinit();
    const canvas = b.canvas;
    const targets = canvas.targets(c) orelse return null;
    const ink = canvas.ink;
    if (r.w <= keys or r.h <= ruler) return canvas.image;
    const notes = c.get(v, "notes");
    const chosen = c.index(notes, c.get(view, "note"));
    const sung = heap.alloc(voice.Sung, c.count(notes)) catch return c.fail("内存不足");
    defer heap.free(sung);
    const bank = !c.matches(v, "singer", "") or c.number(v, "bank") > 0;
    const now = c.number(c.request(), "t");
    if (sung.len != 0 and when.invoke(voice.Notes, .{ v, sung.ptr, sung.len }) == 0) return c.fail("读不到音符时间");
    const label_end = if (chosen) |i| selection(b, c, c.at(notes, i), i, sung[i], bank) else r.w;
    r.gridLines(b, label_end);
    b.box(0, beats_top, r.w, ruler - beats_top, ink.control, 1);
    _ = b.text(6, (ruler + beats_top) / 2, keys - 8, 11, ink.text, "歌词");
    for (sung, 0..) |n, i| {
        const rect = r.lyricRect(clock, n) orelse continue;
        const note = c.at(notes, i);
        const id = c.slice(c.get(note, "$id")) orelse return c.fail("音符缺少标识");
        var buf: [96]u8 = undefined;
        const path = std.fmt.bufPrintSentinel(&buf, "/notes/@{s}/lyric", .{id}, 0) catch return null;
        const recording = Recording.check(c, note, n, bank);
        if (!targets.add(.{ .key = path.ptr, .action = "select", .rect = rect, .label = recording.hint(), .value = c.get(note, "lyric") })) return null;
        const color = if (chosen == i) ink.onSelected else if (recording != .ok) ink.@"error" else if (n.state == 1) ink.muted else ink.text;
        if (chosen == i) canvas.panel(rect, @min(4, rect.w / 2), ink.selected, 1, 0);
        b.box(rect.x, beats_top + 2, @min(1, rect.w), rect.h - 4, color, 0.55);
        const mid = (ruler + beats_top) / 2;
        // Keep a legible lyric in narrow cells. The underline marks even
        // the shortest visible fragment of a clipped note.
        const mark = recording != .ok and rect.w >= 21;
        if (recording != .ok) {
            b.box(rect.x, ruler - 2, rect.w, 2, ink.@"error", 1);
            if (mark) _ = b.text(rect.x + 3, mid, 6, 14, color, "!");
        }
        const inset: f64 = if (mark) 10 else 3;
        const room = rect.w - inset - 1;
        if (room >= 10) _ = b.text(rect.x + inset, mid, room, @min(13, room), color, if (n.state == 1) "休" else c.slice(c.get(note, "lyric")) orelse "");
        if (n.state == 3 and now >= n.start and now < n.end) b.box(rect.x, ruler - 2, rect.w, 2, ink.warning, 1);
    }
    b.clip(r.area());
    // Bring the chosen note to the front. A covered note selected in the
    // list must stay visible and draggable even under an identical note.
    for (sung, 0..) |n, i| {
        if (chosen != i) r.drawNote(c, b, clock, c.at(notes, i), n, bank, false);
    }
    if (chosen) |i| r.drawNote(c, b, clock, c.at(notes, i), sung[i], bank, true);
    if (sung.len != 0) {
        const width: usize = @intFromFloat(@ceil(r.w - keys));
        const tone = heap.alloc(f32, width) catch return c.fail("内存不足");
        defer heap.free(tone);
        const from = clock.seconds(r.start);
        const to = clock.seconds(r.start + r.span);
        if (line.invoke(voice.Pitch, .{ v, from, (to - from) / f(width), tone.ptr, width }) != 0) {
            const transpose = c.number(v, "transpose");
            for (0..2) |pass| {
                var path = b.path(if (pass == 1) ink.trace else ink.background, if (pass == 1) 1 else 0.55, if (pass == 1) 1.5 else 3.5);
                for (tone, 0..) |pitch, j| {
                    if (pitch <= 0) {
                        path.finish();
                        continue;
                    }
                    path.point(r.across(clock.beats(from + (to - from) * f(j) / f(width))), r.up(pitch - transpose));
                }
                path.finish();
            }
        }
    }
    if (c.matches(view, "tool", "bend") and chosen != null and sung[chosen.?].state != 0) {
        const note = c.at(notes, chosen.?);
        const points = c.get(note, "bend");
        for (0..c.count(points)) |i| canvas.node(location(c, r, clock, sung[chosen.?], note, c.at(points, i)), 4.6, true);
    }
    b.restore();
    const x = r.across(clock.beats(now));
    if (x >= keys and x <= r.w) b.box(x - 0.75, ruler, 1.5, r.h - ruler, ink.trace, 0.95);
    if (!bank) _ = b.text(3, beats_top / 2, keys - 4, 10.5, ink.warning, "无声库");
    if (sung.len == 0 and r.w > keys + 54 and r.h > ruler + 38) {
        canvas.panel(.{ .x = keys + 14, .y = r.h - 38, .w = @min(r.w - keys - 28, 250), .h = 26 }, 13, ink.background, 0.9, 0);
        _ = b.text(keys + 27, r.h - 25, r.w - keys - 54, 12.5, ink.warning, if (!bank) "选择歌手或导入私人声库" else "在格子里点一下，写第一个音");
    }
    return targets.output();
}
fn location(c: Call, r: Roll, clock: Clock, n: voice.Sung, note: V, p: V) Canvas.Point {
    const time = n.start + (n.end - n.start) * c.number(p, "at");
    return .{ .x = r.across(clock.beats(time)), .y = r.up(c.number(note, "pitch") + c.number(p, "cents") / 100) };
}
fn choose(c: Call, reply: V, view: V, key: V) void {
    const next = c.clone(view) orelse return;
    c.put(next, "note", key);
    c.put(reply, "view", next);
}
fn replace(c: Call, reply: V, v: V, key: ct.String, note: V) V {
    const rows = c.clone(c.get(v, "notes")) orelse return null;
    c.setByKey(rows, key, note);
    const next = c.clone(v) orelse return null;
    c.put(next, "notes", rows);
    c.put(reply, "values", next);
    return reply;
}
fn hitTest(c: Call, notes: V, view: V, r: Roll, pointer: Canvas.Point) V {
    const key = c.text(c.get(view, "note")) orelse "";
    if (key[0] != 0) {
        const selected = c.byKey(notes, key);
        if (selected != null and Canvas.hitRect(pointer, r.noteRect(c, selected))) return selected;
    }
    var i = c.count(notes);
    while (i > 0) {
        i -= 1;
        const note = c.at(notes, i);
        if (Canvas.hitRect(pointer, r.noteRect(c, note))) return note;
    }
    return null;
}

fn beginBend(c: Call, v: V, view: V, reply: V, g: V, r: Roll, clock: Clock, times: []const voice.Sung, pointer: Canvas.Point) V {
    const notes = c.get(v, "notes");
    const selected = c.index(notes, c.get(view, "note"));
    const hit = hitTest(c, notes, view, r, pointer);
    if (selected == null or times[selected.?].state == 0) {
        if (hit != null) choose(c, reply, view, c.get(hit, "$id"));
        return reply;
    }
    const n = times[selected.?];
    const note = c.at(notes, selected.?);
    const points = c.get(note, "bend");
    const count = c.count(points);
    var locations: [256]Canvas.Point = undefined;
    if (count > locations.len) return c.fail("弯音点超过上限");
    for (locations[0..count], 0..) |*p, i| p.* = location(c, r, clock, n, note, c.at(points, i));
    const near = Canvas.hitNodes(pointer, locations[0..count], 9);
    // Grabbing a handle takes priority over a note underneath the handle.
    if (near == null and hit != null and !c.matches(hit, "$id", c.slice(c.get(note, "$id")) orelse return null)) {
        choose(c, reply, view, c.get(hit, "$id"));
        return reply;
    }
    const sec = clock.seconds(r.beatAxis().unmap(pointer.x));
    if (near == null and (sec < n.start or sec > n.end)) return reply;
    const id = c.get(note, "$id");
    c.put(g, "note", id);
    _ = c.putNumber(g, "start", n.start);
    _ = c.putNumber(g, "end", n.end);
    c.put(reply, "gesture", g);
    if (near) |i| {
        const p = c.at(points, i);
        c.put(g, "point", c.get(p, "$id"));
        c.put(g, "at", c.get(p, "at"));
        c.put(g, "cents", c.get(p, "cents"));
        return reply;
    }
    if (count == locations.len) return c.fail("每个音符最多有 256 个弯音点");
    const at = @round((sec - n.start) / (n.end - n.start) * 1000) / 1000;
    const pitch = r.pitchAxis().unmap(pointer.y);
    const cents = std.math.clamp(@round((pitch - c.number(note, "pitch")) * 100), -2400, 2400);
    var slot: usize = 0;
    while (slot < count and c.number(c.at(points, slot), "at") < at) slot += 1;
    if (slot < count and c.number(c.at(points, slot), "at") == at)
        return c.fail("这里已有弯音点，请拖动原来的点");
    const point = c.object() orelse return null;
    _ = c.putNumber(point, "at", at);
    _ = c.putNumber(point, "cents", cents);
    _ = c.putNumber(g, "at", at);
    _ = c.putNumber(g, "cents", cents);
    // Only a fresh point needs a slot until the host assigns its key.
    _ = c.putNumber(g, "newPoint", f(slot));
    const next = c.array() orelse return null;
    for (0..slot) |i| c.append(next, c.at(points, i));
    c.append(next, point);
    for (slot..count) |i| c.append(next, c.at(points, i));
    const changed = c.clone(note) orelse return null;
    c.put(changed, "bend", next);
    return replace(c, reply, v, c.text(id) orelse return null, changed);
}

fn dragBend(c: Call, note: V, changed: V, reply: V, g: V, r: Roll, clock: Clock, pointer: Canvas.Point) V {
    const points = c.get(note, "bend");
    var id = c.get(g, "point");
    if (id == null) {
        const slot: usize = @intFromFloat(c.number(g, "newPoint"));
        if (slot >= c.count(points)) return c.fail("新增弯音点已不存在");
        id = c.get(c.at(points, slot), "$id");
        const saved = c.clone(g) orelse return null;
        c.put(saved, "point", id);
        c.put(reply, "gesture", saved);
    }
    const key = c.text(id) orelse return c.fail("弯音点缺少标识");
    const old = c.byKey(points, key) orelse return c.fail("要移动的弯音点已不存在");
    const dx = pointer.x - c.number(g, "x");
    const dy = pointer.y - c.number(g, "y");
    var at = c.number(g, "at");
    var cents = c.number(g, "cents");
    // Use the grab offset, even if down was a few pixels off the handle.
    // Keep untouched axes at their original precision, including on click.
    if (@abs(dx) >= 1) {
        const slot = c.index(points, id) orelse return null;
        const lo = if (slot > 0) @min(at, c.number(c.at(points, slot - 1), "at") + 0.001) else 0;
        const hi = if (slot + 1 < c.count(points)) @max(at, c.number(c.at(points, slot + 1), "at") - 0.001) else 1;
        const start = c.number(g, "start");
        const duration = c.number(g, "end") - start;
        const beat = clock.beats(start + at * duration) + dx * r.span / (r.w - keys);
        at = std.math.clamp(@round((clock.seconds(beat) - start) / duration * 1000) / 1000, lo, hi);
    }
    if (@abs(dy) >= 1) cents = std.math.clamp(@round(cents - 100 * dy / r.tall()), -2400, 2400);
    if (at == c.number(old, "at") and cents == c.number(old, "cents")) return changed;
    const p = c.clone(old) orelse return null;
    _ = c.putNumber(p, "at", at);
    _ = c.putNumber(p, "cents", cents);
    const next = c.clone(points) orelse return null;
    c.setByKey(next, key, p);
    c.put(changed, "bend", next);
    return changed;
}
pub fn interact(c: Call, v: V, view: V, event: V, previous: V) V {
    const pointer = Canvas.point(c, event);
    const clock = Clock.read(heap, c.raw, v) catch return c.fail("读不到速度变化");
    defer clock.deinit(heap);
    const r = Roll.read(c, clock, view);
    const x = pointer.x;
    const y = pointer.y;
    const reply = c.object() orelse return null;
    const notes = c.get(v, "notes");
    if (r.w <= keys or r.h <= ruler) return reply;
    const n = c.count(notes);
    const beat = r.beatAxis().unmap(x);
    const pitch = r.pitchAxis().unmap(y);
    if (c.matches(event, "phase", "down")) {
        if (x < keys) return reply;
        if (y < beats_top) return Canvas.TimeRange.beginSeek(c, reply, clock.seconds(beat));
        const g = c.object() orelse return null;
        _ = c.putNumber(g, "x", x);
        _ = c.putNumber(g, "y", y);
        if (y < ruler or c.matches(view, "tool", "bend")) {
            const when = voice.entry(c, "times") orelse return c.fail(missing);
            const times = heap.alloc(voice.Sung, n) catch return c.fail("内存不足");
            defer heap.free(times);
            if (n != 0 and when.invoke(voice.Notes, .{ v, times.ptr, n }) == 0) return c.fail("读不到音符时间");
            if (y >= ruler) return beginBend(c, v, view, reply, g, r, clock, times, pointer);
            for (times, 0..) |time, i| {
                const rect = r.lyricRect(clock, time) orelse continue;
                if (!Canvas.hitRect(pointer, rect)) continue;
                choose(c, reply, view, c.get(c.at(notes, i), "$id"));
                break;
            }
            return reply;
        }
        const hit = hitTest(c, notes, view, r, pointer);
        if (c.matches(view, "tool", "erase")) {
            const i = c.index(notes, c.get(hit, "$id")) orelse return reply;
            const kept = c.array() orelse return null;
            for (0..n) |j| if (j != i) c.append(kept, c.at(notes, j));
            const next = c.clone(v) orelse return null;
            c.put(next, "notes", kept);
            c.put(reply, "values", next);
            return reply;
        }
        if (hit) |note| {
            const a = c.number(note, "beat");
            const length = c.number(note, "duration");
            const right = r.across(a + length);
            choose(c, reply, view, c.get(note, "$id"));
            c.put(g, "note", c.get(note, "$id"));
            _ = c.putNumber(g, "beat", a);
            _ = c.putNumber(g, "length", length);
            _ = c.putNumber(g, "pitch", c.number(note, "pitch"));
            _ = c.putBool(g, "edge", right - x < @min(8, (right - r.across(a)) * 0.3));
        } else {
            const note = c.object() orelse return null;
            const rows = c.clone(notes) orelse return null;
            const next = c.clone(v) orelse return null;
            const a = @max(0, @floor(beat * r.grid + 1e-6) / r.grid);
            const key = @floor(pitch + 0.5);
            if (key < 24 or key > 95) return c.fail("歌声音高须为 MIDI 24 至 95");
            _ = c.putNumber(note, "beat", a);
            _ = c.putNumber(note, "duration", c.number(view, "length"));
            _ = c.putNumber(note, "pitch", key);
            c.append(rows, note);
            c.put(next, "notes", rows);
            c.put(reply, "values", next);
            _ = c.putNumber(g, "beat", a);
            _ = c.putNumber(g, "length", c.number(view, "length"));
            _ = c.putNumber(g, "pitch", key);
            _ = c.putBool(g, "added", true);
        }
        c.put(reply, "gesture", g);
        return reply;
    }
    if (c.get(previous, "seekTo") != null) return Canvas.TimeRange.endSeek(c, reply, event, previous);
    var id = c.get(previous, "note");
    if (id == null and c.number(previous, "added") != 0 and n != 0) {
        // The host assigns a stable key when the first step is accepted.
        id = c.get(c.at(notes, n - 1), "$id");
        const g = c.clone(previous) orelse return null;
        c.put(g, "note", id);
        c.put(reply, "gesture", g);
        choose(c, reply, view, id);
    }
    const key = c.text(id) orelse return reply;
    const note = c.byKey(notes, key) orelse return reply;
    const changed = c.clone(note) orelse return null;
    if (c.get(previous, "at") != null) {
        _ = dragBend(c, note, changed, reply, previous, r, clock, pointer) orelse return null;
    } else {
        const dx = x - c.number(previous, "x");
        const moved = if (@abs(dx) < 3) 0 else dx * r.span / (r.w - keys);
        var a = c.number(previous, "beat");
        var length = c.number(previous, "length");
        var level = c.number(previous, "pitch");
        if (c.number(previous, "edge") != 0) {
            if (moved != 0) length = @max(1 / r.grid, @round((a + length + moved) * r.grid) / r.grid - a);
        } else {
            if (moved != 0) a = @max(0, @round((a + moved) * r.grid) / r.grid);
            const dy = y - c.number(previous, "y");
            if (@abs(dy) >= 3) level = std.math.clamp(level - @round(dy / r.tall()), 24, 95);
        }
        if (a == c.number(note, "beat") and length == c.number(note, "duration") and level == c.number(note, "pitch")) return reply;
        _ = c.putNumber(changed, "beat", a);
        _ = c.putNumber(changed, "duration", length);
        _ = c.putNumber(changed, "pitch", level);
    }
    return replace(c, reply, v, key, changed);
}
