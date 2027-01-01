//! Standard MIDI files 0 and 1. A beat is a quarter note, a tick is 1/PPQ beat.
const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const alloc = std.heap.c_allocator;
const max_notes = @import("roll").max_notes;
const max_tempos = 4096;
fn f(n: anytype) f64 {
    return @floatFromInt(n);
}

const Reader = struct {
    bytes: []const u8,
    fn take(r: *Reader, n: usize) ?[]const u8 {
        if (n > r.bytes.len) return null;
        const chunk = r.bytes[0..n];
        r.bytes = r.bytes[n..];
        return chunk;
    }
    fn int(r: *Reader, comptime T: type) ?T {
        const n = @bitSizeOf(T) / 8;
        const data = r.take(n) orelse return null;
        return std.mem.readInt(T, data[0..n], .big);
    }
    fn variable(r: *Reader) ?u32 {
        var n: u32 = 0;
        for (0..4) |_| {
            const b = r.int(u8) orelse return null;
            n = (n << 7) | (b & 127);
            if (b < 128) return n;
        }
        return null;
    }
};

const Note = struct { tick: u64, end: u64 = 0, key: u16, velocity: u8, next: usize = 0 };
const Tempo = struct {
    tick: u64,
    order: usize,
    us: u24,
    fn less(_: void, a: Tempo, b: Tempo) bool {
        return if (a.tick == b.tick) a.order < b.order else a.tick < b.tick;
    }
};
const File = struct {
    notes: std.ArrayList(Note) = .empty,
    tempos: std.ArrayList(Tempo) = .empty,
    fn deinit(m: *File) void {
        m.notes.deinit(alloc);
        m.tempos.deinit(alloc);
    }
    fn track(m: *File, bytes: []const u8) bool {
        var r: Reader = .{ .bytes = bytes };
        var tick: u64 = 0;
        var status: u8 = 0;
        // Independent per-track FIFO per channel/pitch. Indices are one-based.
        var first: [2048]usize = @splat(0);
        var last: [2048]usize = undefined;
        var active: usize = 0;
        while (r.bytes.len != 0) {
            tick += r.variable() orelse return false;
            if (r.bytes.len == 0) return false;
            if (r.bytes[0] >= 128) status = r.int(u8).?;
            if (status == 255 or status == 240 or status == 247) {
                const meta = if (status == 255) r.int(u8) orelse return false else 0;
                status = 0;
                const len = r.variable() orelse return false;
                const payload = r.take(len) orelse return false;
                if (meta == 47) return len == 0 and r.bytes.len == 0 and active == 0;
                if (meta == 81) {
                    if (len != 3 or m.tempos.items.len > max_tempos) return false;
                    const us = std.mem.readInt(u24, payload[0..3], .big);
                    if (us == 0) return false;
                    m.tempos.append(alloc, .{ .tick = tick, .order = m.tempos.items.len, .us = us }) catch return false;
                }
                continue;
            }
            const pitch = r.int(u8) orelse return false;
            if (status < 128 or status >= 240 or pitch >= 128) return false;
            const kind = status >> 4;
            if (kind == 12 or kind == 13) continue;
            const velocity = r.int(u8) orelse return false;
            if (velocity >= 128) return false;
            const key = @as(u16, status & 15) * 128 + pitch;
            if (kind == 9 and velocity != 0) {
                if (m.notes.items.len >= max_notes) return false;
                m.notes.append(alloc, .{ .tick = tick, .key = key, .velocity = velocity }) catch return false;
                const i = m.notes.items.len;
                if (first[key] == 0) first[key] = i else m.notes.items[last[key] - 1].next = i;
                last[key] = i;
                active += 1;
            } else if (kind == 8 or kind == 9) {
                if (first[key] == 0) return false;
                const note = &m.notes.items[first[key] - 1];
                if (tick <= note.tick) return false;
                note.end = tick;
                first[key] = note.next;
                active -= 1;
            }
        }
        return false;
    }
};

pub fn read(c: ct.Call, v: V, args: V) V {
    const file = c.asset(@intFromFloat(c.number(args, "file"))) orelse return c.fail("无法读取 MIDI 素材");
    const bytes = c.data(file) orelse return c.fail("MIDI 文件过短");
    if (bytes.len < 14) return c.fail("MIDI 文件过短");
    var r: Reader = .{ .bytes = bytes };
    const magic = r.int(u32).?;
    const size = r.int(u32).?;
    const format = r.int(u16).?;
    const tracks = r.int(u16).?;
    const ppq = r.int(u16).?;
    if (magic != 0x4d546864 or size != 6 or format > 1 or tracks == 0 or (format == 0 and tracks != 1) or ppq == 0 or ppq >= 32768)
        return c.fail("需要 PPQ 计时的 MIDI 0 或 1 文件");
    var m: File = .{};
    defer m.deinit();
    const bad = "MIDI 轨道损坏、音符未配对或事件数量超限";
    for (0..tracks) |_| {
        if ((r.int(u32) orelse 0) != 0x4d54726b) return c.fail(bad);
        const len = r.int(u32) orelse return c.fail(bad);
        if (!m.track(r.take(len) orelse return c.fail(bad))) return c.fail(bad);
    }
    if (r.bytes.len != 0) return c.fail("MIDI 末尾存在多余数据");
    std.mem.sortUnstable(Tempo, m.tempos.items, {}, Tempo.less);
    const out = c.clone(v) orelse return c.fail("谱面分配失败");
    const notes = c.array() orelse return c.fail("谱面分配失败");
    const tempos = c.array() orelse return c.fail("谱面分配失败");
    var bpm: f64 = 120;
    for (m.tempos.items, 0..) |t, i| {
        if (i + 1 < m.tempos.items.len and m.tempos.items[i + 1].tick == t.tick) continue;
        if (t.tick == 0) {
            bpm = 60000000 / f(t.us);
        } else {
            const o = c.object() orelse return c.fail("速度分配失败");
            if (!c.putNumber(o, "beat", f(t.tick) / f(ppq)) or !c.putNumber(o, "bpm", 60000000 / f(t.us))) return c.fail("速度分配失败");
            c.append(tempos, o);
        }
    }
    for (m.notes.items) |n| {
        const o = @import("roll").note(c, f(n.tick) / f(ppq), f(n.end - n.tick) / f(ppq), f(n.key % 128), f(n.velocity), 1 + f(n.key / 128)) orelse
            return c.fail("音符分配失败");
        c.append(notes, o);
    }
    if (!c.putNumber(out, "bpm", bpm) or !c.putNumber(out, "midi", 0)) return c.fail("谱面分配失败");
    c.put(out, "notes", notes);
    c.put(out, "tempos", tempos);
    return out;
}

const Event = struct {
    tick: u64,
    track: u8 = 0,
    kind: enum { tempo, off, on },
    key: u16 = 0,
    value: u24 = 0,
    index: usize,
    fn less(_: void, a: Event, b: Event) bool {
        if (a.track != b.track) return a.track < b.track;
        if (a.tick != b.tick) return a.tick < b.tick;
        // At a shared tick release held notes before attacking new ones.
        if (a.kind != b.kind) return @backingInt(a.kind) < @backingInt(b.kind);
        return a.index < b.index;
    }
};
const Writer = struct {
    data: []u8,
    pos: usize = 0,
    fn int(w: *Writer, comptime T: type, v: T) void {
        const n = @bitSizeOf(T) / 8;
        std.mem.writeInt(T, w.data[w.pos..][0..n], v, .big);
        w.pos += n;
    }
    fn variable(w: *Writer, v: u32) void {
        inline for (.{ 21, 14, 7 }) |shift| {
            if (v >> shift != 0) w.int(u8, 128 | @as(u8, @truncate(v >> shift)));
        }
        w.int(u8, @intCast(v & 127));
    }
};

pub fn write(c: ct.Call, v: V, args: V) V {
    const split = c.number(args, "format") != 0;
    const ppq = c.number(args, "ppq");
    const tempos = c.get(v, "tempos");
    const notes = c.get(v, "notes");
    const markers = c.count(tempos) + 1;
    const events = alloc.alloc(Event, markers + c.count(notes) * 2) catch return c.fail("MIDI 内存不足");
    defer alloc.free(events);
    for (0..markers) |i| {
        const tempo = if (i == 0) v else c.at(tempos, i - 1);
        const tick: u64 = if (i == 0) 0 else @intFromFloat(@round(c.number(tempo, "beat") * ppq));
        if (i != 0 and tick <= events[i - 1].tick) return c.fail("两次速度变化重合，请提高每拍刻度");
        events[i] = .{ .tick = tick, .kind = .tempo, .value = @intFromFloat(@round(60000000 / c.number(tempo, "bpm"))), .index = i };
    }
    for (0..c.count(notes)) |i| {
        const o = c.at(notes, i);
        const beat = c.number(o, "beat");
        const a: u64 = @intFromFloat(@round(beat * ppq));
        const b: u64 = @intFromFloat(@round((beat + c.number(o, "duration")) * ppq));
        if (a >= b) return c.fail("音符短于一个刻度，请提高每拍刻度");
        const ch: u8 = @intFromFloat(c.number(o, "channel"));
        const track = if (split) ch else 0;
        const key = @as(u16, ch - 1) * 128 + @as(u16, @intFromFloat(c.number(o, "pitch")));
        events[markers + 2 * i] = .{ .tick = a, .track = track, .kind = .on, .key = key, .value = @intFromFloat(c.number(o, "velocity")), .index = i };
        events[markers + 2 * i + 1] = .{ .tick = b, .track = track, .kind = .off, .key = key, .index = i };
    }
    std.mem.sortUnstable(Event, events, {}, Event.less);
    // Header, up to 17 track headers and ends, at most 10 bytes per event.
    var w: Writer = .{ .data = alloc.alloc(u8, 14 + 17 * 12 + events.len * 10) catch return c.fail("MIDI 内存不足") };
    defer alloc.free(w.data);
    w.int(u32, 0x4d546864);
    w.int(u32, 6);
    w.int(u16, @intFromBool(split));
    w.int(u16, 0);
    w.int(u16, @intFromFloat(ppq));
    var count: u16 = 0;
    var open: [2048]bool = @splat(false);
    var i: usize = 0;
    while (i < events.len) {
        const track = events[i].track;
        count += 1;
        w.int(u32, 0x4d54726b);
        const size = w.pos;
        w.int(u32, 0);
        var tick: u64 = 0;
        while (i < events.len and events[i].track == track) : (i += 1) {
            const e = events[i];
            if (e.tick - tick > 0xfffffff) return c.fail("MIDI 事件间隔过长，请减小每拍刻度");
            w.variable(@intCast(e.tick - tick));
            tick = e.tick;
            if (e.kind == .tempo) {
                w.int(u24, 0xff5103);
                w.int(u24, e.value);
            } else {
                if (e.kind == .on and open[e.key]) return c.fail("同通道同音高重叠，请先错开或分配不同通道");
                open[e.key] = e.kind == .on;
                const status: u8 = if (e.kind == .on) 0x90 else 0x80;
                w.int(u8, status + @as(u8, @intCast(e.key / 128)));
                w.int(u8, @intCast(e.key % 128));
                w.int(u8, @intCast(e.value));
            }
        }
        w.int(u32, 0x00ff2f00);
        std.mem.writeInt(u32, w.data[size..][0..4], @intCast(w.pos - size - 4), .big);
    }
    std.mem.writeInt(u16, w.data[10..12], count, .big);
    const buffer = c.buffer(w.pos) orelse return c.fail("MIDI 生成失败");
    @memcpy(buffer.bytes, w.data[0..w.pos]);
    const id = c.store("Score.mid", buffer.value);
    if (id == 0) return c.fail("存储 MIDI 失败");
    const out = c.clone(v) orelse return c.fail("复制谱面失败");
    if (!c.putNumber(out, "midi", f(id))) return c.fail("复制谱面失败");
    return out;
}
