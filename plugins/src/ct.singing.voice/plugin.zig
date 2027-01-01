//! The singer behind ct.singing, called by symbol. See ../Singing.zig.
const std = @import("std");
const ct = @import("cutrans");
const s = @import("signals.zig");
const vocal = @import("vocal.zig");
const score = @import("score.zig");
const engine = @import("resampler.zig");
const importer = @import("import.zig");
const lyrics = @import("lyrics.zig");
const V = ct.Value;

fn oops(c: *ct.CT, err: anyerror) V {
    return c.fail.?(c, switch (err) {
        error.Cancelled => "已取消导入声库",
        error.NotAnArchive => "请选择 UTAU 声库的 ZIP 压缩包",
        error.BrokenArchive, error.UnknownCompression => "这个 ZIP 已损坏，或用了不支持的压缩方式",
        error.NoVoice => "压缩包里没有可用的声库，需要 oto.ini 和对应的 WAV",
        error.UnknownEncoding => "声库的文字编码无法识别，需要 UTF-8 或 Shift JIS",
        error.VoiceTooLarge => "声库太大，展开后超过 3 GB",
        error.MissingSyllable => "歌词不能以延长号开头，请先填要延长的音节",
        error.OutOfMemory => "内存不足",
        else => "歌声处理失败",
    });
}

/// Mono samples into `out`. Silence without a voice or without notes.
export fn ct_singing_render(c: *ct.CT, values: V, first: i64, frames: usize, rate: f64, out: [*]f32) c_int {
    const samples = out[0..frames];
    @memset(samples, 0);

    var arena = std.heap.ArenaAllocator.init((ct.Call{ .raw = c }).allocator());
    defer arena.deinit();
    const from = @as(f64, @floatFromInt(first)) / rate;
    // Pages of the engine reach a little past both ends of the window.
    const song = score.Score.read(arena.allocator(), c, values, from - 0.03, from + s.d(frames) / rate + 0.03) catch return 0;
    for (song.notes) |note| {
        if (!note.rest() and note.level > 0 and note.start < from + s.d(frames) / rate + 0.21 and note.end() > from - 0.12) break;
    } else return 1;
    const bank = (score.bank(c, values) catch return 0) orelse return 1;
    defer bank.release();
    const part = song.part(rate);
    _ = engine.render(&part, &bank.value, @floatFromInt(first), samples);
    return 1;
}
const Sung = @import("voice").Sung;
/// Like ct_singing_notes, without resolving recordings. States 0, 1 and 2
/// denote a covered note, a rest and an active slot respectively.
export fn ct_singing_times(c: *ct.CT, values: V, out: [*]Sung, count: usize) c_int {
    var arena = std.heap.ArenaAllocator.init((ct.Call{ .raw = c }).allocator());
    defer arena.deinit();
    const live = score.timeline(arena.allocator(), c, values) catch return 0;
    @memset(out[0..count], .{ .start = 0, .end = 0, .lead = 0, .state = 0 });
    const call: ct.Call = .{ .raw = c };
    const rows = call.get(values, "notes");
    for (live) |slot| {
        if (slot.row >= count) continue;
        const row = call.at(rows, slot.row);
        const rest = vocal.isRest(call.slice(call.get(row, "lyric")) orelse "");
        out[slot.row] = .{ .start = slot.start, .end = slot.end, .lead = 0, .state = if (rest) 1 else 2 };
    }
    return 1;
}
/// One entry for each row of /notes: its time in seconds, and whether the
/// voice can sing it (0 covered by another note, 1 rest, 2 not found, 3 fine).
export fn ct_singing_notes(c: *ct.CT, values: V, out: [*]Sung, count: usize) c_int {
    var arena = std.heap.ArenaAllocator.init((ct.Call{ .raw = c }).allocator());
    defer arena.deinit();
    const song = score.Score.read(arena.allocator(), c, values, -1e9, 1e9) catch return 0;
    @memset(out[0..count], .{ .start = 0, .end = 0, .lead = 0, .state = 0 });
    const part = song.part(48000);
    const bank = for (song.notes) |note| {
        if (!note.rest()) break score.bank(c, values) catch return 0;
    } else null;
    defer if (bank) |b| b.release();
    for (song.slots, 0..) |slot, i| {
        if (slot.row >= count) continue;
        const o = &out[slot.row];
        o.* = .{ .start = slot.start, .end = slot.end, .lead = 0, .state = if (part.notes[i].rest()) 1 else 2 };
        if (o.state == 1 or bank == null) continue;
        if (part.tied(i)) {
            o.state = 3;
        } else if (engine.Line.prepare(&part, &bank.?.value, i)) |line| {
            o.state = 3;
            o.lead = line.lead;
        }
    }
    return 1;
}
/// The sung pitch in MIDI semitones at evenly spaced times. 0 where nobody sings.
export fn ct_singing_pitch(c: *ct.CT, values: V, first: f64, step: f64, out: [*]f32, count: usize) c_int {
    var arena = std.heap.ArenaAllocator.init((ct.Call{ .raw = c }).allocator());
    defer arena.deinit();
    const song = score.Score.read(arena.allocator(), c, values, first, first + step * s.d(count)) catch return 0;
    const part = song.part(48000);
    for (out[0..count], 0..) |*y, i| {
        const t = first + step * s.d(i);
        const k = vocal.find(part.notes, t);
        y.* = if (k < part.notes.len and part.notes[k].start <= t and !part.notes[k].rest()) part.tone(k, t) else 0;
    }
    return 1;
}
/// One syllable per note, as an array of strings.
export fn ct_singing_lyrics(c: *ct.CT, text: [*:0]const u8) V {
    var arena = std.heap.ArenaAllocator.init((ct.Call{ .raw = c }).allocator());
    defer arena.deinit();
    const a = arena.allocator();
    const words = lyrics.split(a, std.mem.span(text)) catch |err| return oops(c, err);
    const out = c.array.?(c);
    for (words) |w| c.append.?(c, out, c.str.?(c, a.dupeSentinel(u8, w, 0) catch |err| return oops(c, err)));
    return out;
}
const Import = struct {
    c: *ct.CT,
    value: V = null,
    fn open(raw: *anyopaque, size: usize) ?[]u8 {
        const self: *Import = @ptrCast(@alignCast(raw));
        var bytes: ?*anyopaque = null;
        self.value = self.c.buffer.?(self.c, size, &bytes);
        return @as([*]u8, @ptrCast(bytes orelse return null))[0..size];
    }
    fn report(raw: *anyopaque, x: f64, message: [:0]const u8) bool {
        const self: *Import = @ptrCast(@alignCast(raw));
        return self.c.progress.?(self.c, x, message.ptr) != 0;
    }
};
/// Turn the bytes of a UTAU archive into a voice. `counts` receives files,
/// names, recordings with a guessed pitch, missing files, unusable names.
export fn ct_singing_import(c: *ct.CT, zip: [*]const u8, size: usize, counts: [*]usize) V {
    var job = Import{ .c = c };
    const r = importer.build((ct.Call{ .raw = c }).allocator(), zip[0..size], .{ .context = &job, .open = Import.open }, .{ .context = &job, .report = Import.report }) catch |err| return oops(c, err);
    counts[0..5].* = .{ r.files, r.names, r.guessed, r.missing, r.empty };
    return job.value;
}
