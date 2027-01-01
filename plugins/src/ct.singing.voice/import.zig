//! A UTAU voicebank archive becomes one block of samples, cycle marks and
//! names that can be sung from directly.
const std = @import("std");
const lib = @import("bank.zig");
const cycles = @import("cycles.zig");
const zip = @import("zip.zig");
const s = @import("signals.zig");
const Thread = @import("threads").Thread;
const f = s.f;
const S = []const u8;
const A = std.mem.Allocator;
const ends = std.ascii.endsWithIgnoreCase;

pub const Progress = struct { context: *anyopaque, report: *const fn (*anyopaque, f64, [:0]const u8) bool };
/// Room for the finished bank. The importer knows the exact size by then.
pub const Sink = struct { context: *anyopaque, open: *const fn (*anyopaque, usize) ?[]u8 };
pub const Report = struct { files: usize = 0, names: usize = 0, guessed: usize = 0, missing: usize = 0, empty: usize = 0 };

const Ref = struct {
    alias: S,
    path: S,
    values: [5]f32,
    fn less(_: void, a: Ref, b: Ref) bool {
        return std.mem.lessThan(u8, a.alias, b.alias);
    }
};
const Recording = struct {
    pcm: []i16 = &.{},
    marks: []lib.Mark = &.{},
    rate: u32 = 0,
    typical: f32 = 300,
    guessed: bool = false,
    ready: bool = false,
    pcm_at: u32 = 0,
    marks_at: u32 = 0,
};
fn wave(a: A, bytes: S, rate: *u32) ![]i16 {
    const int = zip.int;
    if (bytes.len < 44 or !std.mem.eql(u8, bytes[0..4], "RIFF") or !std.mem.eql(u8, bytes[8..12], "WAVE")) return error.InvalidPcm;
    var channels: usize = 0;
    var samples: S = "";
    var pos: usize = 12;
    while (pos + 8 <= bytes.len) {
        const id = bytes[pos..][0..4];
        const len: usize = int(u32, bytes, pos + 4);
        pos += 8;
        const data = bytes[pos..][0..@min(len, bytes.len - pos)];
        if (std.mem.eql(u8, id, "fmt ")) {
            if (data.len < 16 or int(u16, data, 0) != 1 or int(u16, data, 14) != 16) return error.InvalidPcm;
            channels = int(u16, data, 2);
            rate.* = int(u32, data, 4);
        } else if (std.mem.eql(u8, id, "data")) samples = data;
        pos += len + (len & 1);
    }
    if (rate.* < 16000 or rate.* > 192000 or (channels != 1 and channels != 2)) return error.InvalidPcm;
    const pcm = try a.alloc(i16, samples.len / (2 * channels));
    for (pcm, 0..) |*v, i| {
        const left = int(i16, samples, i * 2 * channels);
        v.* = if (channels == 1) left else @intCast(@divTrunc(@as(i32, left) + int(i16, samples, i * 4 + 2), 2));
    }
    return pcm;
}
const Oto = struct {
    a: A,
    refs: std.ArrayList(Ref) = .empty,
    seen: std.StringHashMapUnmanaged(void) = .empty,

    fn read(o: *Oto, folder: S, ini: S) !void {
        var rows = std.mem.tokenizeAny(u8, ini, "\r\n");
        while (rows.next()) |raw| {
            const line = std.mem.trim(u8, raw, " \t");
            if (line.len == 0 or line[0] == '#' or line[0] == ';') continue;
            // One unreadable row should not cost the whole voice.
            const pivot = std.mem.findScalar(u8, line, '=') orelse continue;
            const name = std.mem.trim(u8, line[0..pivot], " \t");
            if (!ends(name, ".wav")) continue;
            var fields = std.mem.splitScalar(u8, line[pivot + 1 ..], ',');
            var alias = fields.next() orelse continue;
            if (alias.len == 0) alias = name[0 .. name.len - 4];
            if (alias.len == 0 or alias.len > 240 or o.seen.contains(alias)) continue;
            var nums: [5]f32 = @splat(0);
            for (&nums) |*p| p.* = number(std.mem.trim(u8, fields.next() orelse break, " \t"));
            try o.seen.put(o.a, alias, {});
            try o.refs.append(o.a, .{ .alias = alias, .path = try std.mem.concat(o.a, u8, &.{ folder, name }), .values = nums });
        }
    }
};
/// Plain decimal numbers. The general parser needs quad precision, which a
/// package cannot bring along.
fn number(text: S) f32 {
    var x: f64 = 0;
    var scale: f64 = 0;
    for (text, 0..) |ch, i| switch (ch) {
        '0'...'9' => {
            x = x * 10 + s.d(ch - '0');
            scale *= 10;
        },
        '.' => scale = 1,
        '-', '+' => if (i != 0) return 0,
        else => return 0,
    };
    if (scale > 1) x /= scale;
    if (!(x < 3600000)) return 0;
    return @floatCast(if (text.len > 0 and text[0] == '-') -x else x);
}
const Work = struct {
    heap: A,
    raw: S,
    dir: *const std.StringHashMapUnmanaged(zip.Entry),
    names: []const S,
    out: []Recording,
    next: std.atomic.Value(usize) = .init(0),
    done: std.atomic.Value(usize) = .init(0),
    stop: std.atomic.Value(bool) = .init(false),

    fn run(raw: *anyopaque) void {
        const w: *Work = @ptrCast(@alignCast(raw));
        var scratch = std.heap.ArenaAllocator.init(w.heap);
        defer scratch.deinit();
        while (!w.stop.load(.monotonic)) {
            const i = w.next.fetchAdd(1, .monotonic);
            if (i >= w.names.len) return;
            _ = scratch.reset(.retain_capacity);
            w.one(scratch.allocator(), w.names[i], &w.out[i]) catch {};
            _ = w.done.fetchAdd(1, .release);
        }
    }
    fn one(w: *Work, a: A, name: S, r: *Recording) !void {
        const pcm = try wave(a, try zip.unpack(a, w.raw, w.dir.get(name) orelse return), &r.rate);
        const map = try std.fmt.allocPrint(a, "{s}_wav.frq", .{name[0 .. name.len - 4]});
        const frq = if (w.dir.get(map)) |e| cycles.Frq.read(try zip.unpack(a, w.raw, e)) else cycles.Frq{};
        const marks = try cycles.marks(a, pcm, frq, r.rate);
        r.typical = frq.typical;
        r.guessed = frq.n == 0;
        r.pcm = try w.heap.dupe(i16, pcm);
        errdefer w.heap.free(r.pcm);
        r.marks = try w.heap.dupe(lib.Mark, marks);
        r.ready = true;
    }
};

pub fn build(heap: A, raw: S, sink: Sink, progress: Progress) !Report {
    var arena = std.heap.ArenaAllocator.init(heap);
    defer arena.deinit();
    const a = arena.allocator();
    var dir: std.StringHashMapUnmanaged(zip.Entry) = .empty;
    var oto = Oto{ .a = a };
    var tables: std.ArrayList(S) = .empty;
    var z = try zip.Archive.open(raw);
    while (try z.next()) |e| {
        if (!(ends(e.name, ".wav") or ends(e.name, ".frq") or ends(e.name, "oto.ini"))) continue;
        const name = zip.utf8(a, e.name) catch continue;
        try dir.put(a, name, e);
        if (std.ascii.eqlIgnoreCase(name, "oto.ini") or ends(name, "/oto.ini") or ends(name, "\\oto.ini")) try tables.append(a, name);
    }
    for (tables.items) |name| try oto.read(name[0 .. name.len - 7], try zip.utf8(a, try zip.unpack(a, raw, dir.get(name).?)));
    if (oto.refs.items.len == 0) return error.NoVoice;
    std.mem.sort(Ref, oto.refs.items, {}, Ref.less);

    var report = Report{};
    var index: std.StringHashMapUnmanaged(u32) = .empty;
    var names: std.ArrayList(S) = .empty;
    for (oto.refs.items) |ref| {
        const slot = try index.getOrPut(a, ref.path);
        if (slot.found_existing) continue;
        slot.value_ptr.* = @intCast(names.items.len);
        try names.append(a, ref.path);
    }
    const recordings = try a.alloc(Recording, names.items.len);
    @memset(recordings, .{});
    defer for (recordings) |r| if (r.ready) {
        heap.free(r.pcm);
        heap.free(r.marks);
    };
    var work = Work{ .heap = heap, .raw = raw, .dir = &dir, .names = names.items, .out = recordings };
    var threads: [8]Thread = undefined;
    var running: usize = 0;
    while (running < threads.len) : (running += 1) threads[running] = Thread.start(Work.run, &work) orelse break;
    if (running == 0) Work.run(&work);
    var alive = true;
    while (alive and work.done.load(.acquire) < names.items.len) {
        alive = progress.report(progress.context, 0.02 + 0.9 * s.d(work.done.load(.monotonic)) / s.d(names.items.len), "正在分析每条录音");
        @import("threads").sleepMs(20);
    }
    if (!alive) work.stop.store(true, .monotonic);
    for (threads[0..running]) |t| t.join();
    if (!alive) return error.Cancelled;

    var size: usize = @sizeOf(lib.Header);
    const align16 = struct {
        fn up(n: usize) usize {
            return (n + 15) & ~@as(usize, 15);
        }
    }.up;
    var pulses: usize = 0;
    for (recordings) |*r| {
        if (!r.ready) continue;
        r.pcm_at = @intCast(size);
        size = align16(size + r.pcm.len * 2);
        r.marks_at = @intCast(size);
        size = align16(size + r.marks.len * @sizeOf(lib.Mark));
        if (size > 3 << 30) return error.VoiceTooLarge;
        pulses += r.marks.len;
        report.files += 1;
        if (r.guessed) report.guessed += 1;
    }
    var rows: std.ArrayList(lib.Row) = .empty;
    var text: std.ArrayList(u8) = .empty;
    for (oto.refs.items) |ref| {
        const r = recordings[index.get(ref.path).?];
        if (!r.ready) {
            report.missing += 1;
            continue;
        }
        const unit = f(r.rate) / 1000;
        const v = ref.values;
        const frames = f(r.pcm.len);
        const begin = unit * v[0];
        const end = @min(frames, if (v[2] >= 0) frames - unit * v[2] else begin - unit * v[2]);
        const anchor = begin + unit * v[3];
        if (!(anchor < end and anchor >= begin and end > 0 and end - begin >= 32)) {
            report.empty += 1;
            continue;
        }
        var energy: f32 = 0;
        var n: usize = 0;
        for (r.marks) |m| if (m.center >= anchor and m.center <= end) {
            n += 1;
            energy += m.rms * m.rms;
        };
        try rows.append(a, .{
            .alias = @intCast(size + text.items.len),
            .len = @intCast(ref.alias.len),
            .pcm = r.pcm_at,
            .frames = @intCast(r.pcm.len),
            .marks = r.marks_at,
            .pulses = @intCast(r.marks.len),
            .rate = r.rate,
            .typical = r.typical,
            .begin = begin,
            .fixed = @max(begin, @min(end, begin + unit * v[1])),
            .end = end,
            .anchor = anchor,
            .overlap = begin + unit * v[4],
            .level = @sqrt(energy / @max(1, f(n))),
        });
        try text.appendSlice(a, ref.alias);
    }
    if (rows.items.len == 0) return error.NoVoice;
    report.names = rows.items.len;
    const directory = align16(size + text.items.len);
    const total = directory + rows.items.len * @sizeOf(lib.Row);
    if (!progress.report(progress.context, 0.95, "正在写成声库")) return error.Cancelled;
    const out = sink.open(sink.context, total) orelse return error.OutOfMemory;
    const header = lib.Header{ .size = @intCast(total), .count = @intCast(rows.items.len), .files = @intCast(report.files), .directory = @intCast(directory), .mark_count = @intCast(pulses) };
    @memcpy(out[0..@sizeOf(lib.Header)], std.mem.asBytes(&header));
    for (recordings) |r| if (r.ready) {
        @memcpy(out[r.pcm_at..][0 .. r.pcm.len * 2], std.mem.sliceAsBytes(r.pcm));
        @memcpy(out[r.marks_at..][0 .. r.marks.len * @sizeOf(lib.Mark)], std.mem.sliceAsBytes(r.marks));
    };
    @memcpy(out[size..][0..text.items.len], text.items);
    @memcpy(out[directory..], std.mem.sliceAsBytes(rows.items));
    if (lib.Bank.open(out) == null) return error.NoVoice;
    return report;
}
test "decimal positions" {
    for ([_]S{ "12.5", "-3", "", "x", "100.25 " }, [_]f32{ 12.5, -3, 0, 0, 0 }) |a, b| try std.testing.expectEqual(b, number(a));
}
