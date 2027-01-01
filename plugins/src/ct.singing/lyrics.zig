//! A paste either fits its stated range or leaves the whole score alone.
const std = @import("std");
const ct = @import("cutrans");
const voice = @import("voice");
const V = ct.Value;
const Call = ct.Call;

fn lines(c: Call, text: ct.String) V {
    const out = c.array() orelse return null;
    // A terminator ends one row. A second one is a real, empty row.
    var rest = std.mem.span(text);
    while (rest.len > 0) {
        const n = std.mem.findAny(u8, rest, "\r\n") orelse rest.len;
        const line = c.allocator().dupeSentinel(u8, rest[0..n], 0) catch return c.fail("内存不足");
        defer c.allocator().free(line);
        c.append(out, c.str(line.ptr) orelse return null);
        if (n == rest.len) break;
        rest = rest[n + (if (std.mem.startsWith(u8, rest[n..], "\r\n")) @as(usize, 2) else 1) ..];
    }
    return out;
}

const Slot = struct {
    start: f64,
    key: ct.String,
    // Valid only on the same unmodified-order snapshot used to sort a range.
    position: ?usize = null,
    fn earlier(_: void, a: Slot, b: Slot) bool {
        return a.start < b.start;
    }
    fn find(slots: []const Slot, key: ct.String) ?usize {
        for (slots, 0..) |s, i| if (ct.equal(s.key, std.mem.span(key))) return i;
        return null;
    }
};

fn fill(c: Call, v: V, words: V, slots: []const Slot, literal: bool, exact: bool) V {
    const count = c.count(words);
    if (count > slots.len or (exact and count != slots.len)) {
        var buf: [192]u8 = undefined;
        return c.fail(std.fmt.bufPrintSentinel(&buf, "歌词有 {d} {s}，{s}有 {d} 个可填音符，请核对起止音和休止", .{
            count,
            if (literal) "行" else "个字",
            if (exact) "选定范围内" else "从这里起",
            slots.len,
        }, 0) catch "歌词和音符数量不同");
    }
    const notes = c.get(v, "notes");
    const rows = c.clone(notes) orelse return null;
    for (slots[0..count], 0..) |slot, k| {
        const word = c.at(words, k);
        const text = c.slice(word) orelse return c.fail("歌词项需要文本");
        if (literal and std.mem.eql(u8, text, "_")) continue;
        const old = if (slot.position) |i| c.at(notes, i) else c.byKey(notes, slot.key);
        if (old == null or !c.matches(old, "$id", std.mem.span(slot.key))) return c.fail("找不到要填的音符");
        if (c.matches(old, "lyric", text)) continue;
        const row = c.clone(old) orelse return null;
        c.put(row, "lyric", word);
        if (!c.putText(row, "alias", "")) return null;
        // The writable shallow copy has no shared key index. Reuse the
        // position we already resolved instead of scanning it once per row.
        if (slot.position) |i| c.set(rows, i, row) else c.setByKey(rows, slot.key, row);
    }
    const next = c.clone(v) orelse return null;
    c.put(next, "notes", rows);
    return next;
}

pub fn paste(c: Call, v: V, args: V) V {
    const literal = c.number(args, "lines") != 0;
    const text = c.text(c.get(args, "text")) orelse "";
    const words = if (literal) lines(c, text) else blk: {
        const split = voice.entry(c, "lyrics") orelse return c.fail("缺少歌词拆分引擎");
        break :blk split.invoke(voice.Lyrics, .{text});
    };
    if (words == null) return null;
    if (c.count(words) == 0) return c.fail("没有读到歌词");
    const notes = c.get(v, "notes");
    const from = c.text(c.get(args, "note")) orelse "";
    const to = c.text(c.get(args, "end")) orelse "";
    const skip = c.number(args, "skipRests") != 0;
    if (from[0] != 0 and ct.equal(from, std.mem.span(to))) {
        // A keyed single-note edit has no dependency on the timeline or order.
        const row = c.byKey(notes, from) orelse return c.fail("找不到指定的音符");
        if (skip and (c.matches(row, "lyric", "") or c.matches(row, "lyric", "R") or c.matches(row, "lyric", "休")))
            return c.fail("指定音符是休止，请关闭「跳过原有休止」");
        return fill(c, v, words, &.{.{ .start = 0, .key = from }}, literal, true);
    }
    const when = voice.entry(c, "times") orelse return c.fail("缺少歌声时间表");
    const times = c.allocator().alloc(voice.Sung, c.count(notes)) catch return c.fail("内存不足");
    defer c.allocator().free(times);
    if (times.len != 0 and when.invoke(voice.Notes, .{ v, times.ptr, times.len }) == 0) return c.fail("读不到音符时间");
    const slots = c.allocator().alloc(Slot, times.len) catch return c.fail("内存不足");
    defer c.allocator().free(slots);
    var used: usize = 0;
    for (times, 0..) |n, i| {
        if (n.state == 0 or (skip and n.state == 1)) continue;
        const key = c.text(c.get(c.at(notes, i), "$id")) orelse return c.fail("音符缺少标识");
        slots[used] = .{ .start = n.start, .key = key, .position = i };
        used += 1;
    }
    const order = slots[0..used];
    std.mem.sort(Slot, order, {}, Slot.earlier);
    const first = if (from[0] == 0) 0 else Slot.find(order, from) orelse return c.fail("起始音符被覆盖或已跳过，请重新选择");
    const until = if (to[0] == 0) used else 1 + (Slot.find(order, to) orelse return c.fail("结束音符被覆盖或已跳过，请重新选择"));
    if (first > until or (to[0] != 0 and first == until)) return c.fail("结束音符在起始音符之前");
    return fill(c, v, words, order[first..until], literal, to[0] != 0);
}
