//! Hearing for other packages, called by symbol. See ../Listen.zig.
const std = @import("std");
const ct = @import("cutrans");
const sig = @import("signals.zig");
const detector = @import("detector.zig");
const beat = @import("beat.zig");
const harmony = @import("chroma.zig");
const loudness = @import("metering");
const Thread = @import("threads").Thread;
const V = ct.Value;
const A = std.mem.Allocator;
const heap = std.heap.c_allocator;
const step_ms = 10;
const stride = step_ms * 48;

const Cell = @import("hearing").Cell;
const Options = @import("hearing").Options;
const Study = struct {
    stereo: []const f32,
    mono: []const f32,
    o: *const Options,
    cells: []Cell,
    pitch: ?[]sig.Event = null,
    tempo: ?beat.Beat = null,
    frames: []harmony.Frame = &.{},
    meter: loudness.Readout = .{},
    failed: std.atomic.Value(bool) = .init(false),
    left: std.atomic.Value(u32) = .init(4),

    fn melody(s: *Study, a: A) anyerror!void {
        const c = try detector.pitch(a, s.mono, .{ .low = s.o.low_hz, .high = s.o.high_hz, .gate_db = s.o.gate_db, .step_ms = step_ms });
        for (s.cells, 0..) |*cell, i| if (i < c.values.len and c.values[i] > 0) {
            cell.midi = sig.midi(c.values[i]);
            cell.sure = c.weights[i];
        };
        s.pitch = try detector.notes(a, c, .{ .min_ms = s.o.shortest, .min_weight = s.o.sure });
    }
    fn pulse(s: *Study, a: A) anyerror!void {
        s.tempo = try beat.estimate(a, s.mono, .{ .low = s.o.slow_bpm, .high = s.o.fast_bpm });
    }
    fn chords(s: *Study, a: A) anyerror!void {
        s.frames = try harmony.analyze(a, s.mono, .{});
    }
    fn measure(s: *Study, _: A) anyerror!void {
        const m = try heap.create(loudness.Meter);
        defer heap.destroy(m);
        m.* = loudness.Meter.init(48000);
        for (0..s.stereo.len / 2) |i| m.tick(.{ s.stereo[2 * i], s.stereo[2 * i + 1] }, 48000, 0, false);
        s.meter = m.out;
    }
    fn job(comptime work: fn (*Study, A) anyerror!void) fn (*anyopaque) void {
        return struct {
            fn run(raw: *anyopaque) void {
                const t: *Task = @ptrCast(@alignCast(raw));
                work(t.study, t.arena.allocator()) catch t.study.failed.store(true, .monotonic);
                _ = t.study.left.fetchSub(1, .release);
            }
        }.run;
    }
};
const Task = struct { study: *Study, arena: std.heap.ArenaAllocator };

fn put(c: *ct.CT, o: V, key: [*:0]const u8, x: f64) void {
    c.put.?(c, o, key, c.num.?(c, x));
}
/// Tempo, key, chords, melody and loudness of up to half an hour of stereo
/// 48 kHz sound. Times in the result are seconds from its beginning.
export fn ct_listen_study(c: *ct.CT, stereo: [*]const f32, frames: usize, o: *const Options) V {
    return study(c, stereo[0 .. frames * 2], o) catch |err| c.fail.?(c, switch (err) {
        error.Cancelled => "已取消",
        error.OutOfMemory => "内存不足，请缩短范围",
        else => "分析失败，请检查频率和速度范围",
    });
}
fn study(c: *ct.CT, stereo: []const f32, o: *const Options) !V {
    if (stereo.len < 9600) return error.TooShort;
    const mono = try heap.alloc(f32, stereo.len / 2);
    defer heap.free(mono);
    for (mono, 0..) |*v, i| v.* = 0.5 * (stereo[2 * i] + stereo[2 * i + 1]);
    var bytes: ?*anyopaque = null;
    const count = (mono.len + stride - 1) / stride;
    const overview = c.buffer.?(c, count * @sizeOf(Cell), &bytes);
    const cells = @as([*]Cell, @ptrCast(@alignCast(bytes orelse return error.OutOfMemory)))[0..count];
    for (cells, 0..) |*cell, i| {
        const part = mono[i * stride .. @min(mono.len, (i + 1) * stride)];
        var sum: f32 = 0;
        for (part) |v| {
            cell.low = @min(cell.low, v);
            cell.high = @max(cell.high, v);
            sum += v * v;
        }
        cell.rms = @sqrt(sum / sig.f(part.len));
    }
    var s = Study{ .stereo = stereo, .mono = mono, .o = o, .cells = cells };
    var tasks: [4]Task = undefined;
    for (&tasks) |*t| t.* = .{ .study = &s, .arena = .init(heap) };
    defer for (&tasks) |*t| t.arena.deinit();
    var threads: [4]?Thread = @splat(null);
    inline for (.{ Study.melody, Study.pulse, Study.chords, Study.measure }, 0..) |work, i| {
        const run = comptime Study.job(work);
        threads[i] = Thread.start(run, &tasks[i]);
        if (threads[i] == null) run(&tasks[i]);
    }
    var alive = true;
    while (s.left.load(.acquire) > 0) {
        const done: f64 = @floatFromInt(4 - s.left.load(.monotonic));
        if (alive) alive = c.progress.?(c, 0.5 + 0.12 * done, "正在分析") != 0;
        @import("threads").sleepMs(20);
    }
    for (threads) |t| if (t) |thread| thread.join();
    if (!alive) return error.Cancelled;
    if (s.failed.load(.monotonic)) return error.AnalysisFailed;

    const out = c.object.?(c);
    c.put.?(c, out, "overview", overview);
    put(c, out, "bpm", if (s.tempo) |t| t.bpm else 0);
    put(c, out, "first", if (s.tempo) |t| t.first else 0);
    put(c, out, "steady", if (s.tempo) |t| t.confidence else 0);
    put(c, out, "loudness", s.meter.integrated);
    put(c, out, "peak", s.meter.peak);
    notes(c, out, &s);
    chords(c, out, &s);
    return out;
}
fn notes(c: *ct.CT, out: V, s: *const Study) void {
    var top: f32 = 1e-4;
    for (s.cells) |cell| top = @max(top, cell.rms);
    const list = c.array.?(c);
    for (s.pitch.?) |e| {
        const from = @min(s.cells.len, sig.idx(e.time * 100));
        const part = s.cells[from..@min(s.cells.len, from + 1 + sig.idx(e.duration * 100))];
        var loud: f32 = 0;
        for (part) |cell| loud = @max(loud, cell.rms);
        const row = c.object.?(c);
        put(c, row, "time", e.time);
        put(c, row, "duration", e.duration);
        put(c, row, "pitch", e.value);
        put(c, row, "sure", e.confidence);
        put(c, row, "strength", @sqrt(loud / top));
        c.append.?(c, list, row);
    }
    c.put.?(c, out, "notes", list);
}
/// One chord per beat, joined while it stays the same.
fn chords(c: *ct.CT, out: V, s: *const Study) void {
    const hop = 0.05;
    const length = if (s.tempo) |t| 60 / t.bpm else 0.5;
    const first = if (s.tempo) |t| t.first else 0;
    var whole: [12]f32 = @splat(0);
    const list = c.array.?(c);
    var last: ?u8 = null;
    var row: V = null;
    var beats: usize = 0;
    var t: f64 = first;
    const end = @as(f64, @floatFromInt(s.frames.len)) * hop;
    while (t < end) : (t += length) {
        var sum: [12]f32 = @splat(0);
        for (s.frames[sig.idx(t / hop)..@min(s.frames.len, @max(sig.idx(t / hop) + 1, sig.idx((t + length) / hop)))]) |f| {
            for (&sum, f.chroma) |*x, v| x.* += v * f.rms;
            // The bass tells an inversion from another chord.
            if (f.bass > 0) sum[@as(usize, @intFromFloat(@round(f.bass))) % 12] += 0.35 * f.rms;
        }
        for (&whole, sum) |*x, v| x.* += v;
        const name = harmony.chord(sum);
        if (name != null and name == last) {
            beats += 1;
            put(c, row, "duration", length * @as(f64, @floatFromInt(beats)));
        } else if (name) |n| {
            row = c.object.?(c);
            put(c, row, "time", t);
            put(c, row, "duration", length);
            put(c, row, "chord", @floatFromInt(n));
            c.append.?(c, list, row);
            beats = 1;
        }
        last = name;
    }
    c.put.?(c, out, "chords", list);
    // Overtones of a single voice point to a wrong key. Where a melody was
    // heard, its notes count for more than the spectrum.
    var total: f32 = 0;
    for (whole) |v| total += v;
    const share = 2 * total / @as(f32, @floatCast(@max(0.5, end)));
    for (s.pitch.?) |e| whole[@as(usize, @intFromFloat(@round(e.value))) % 12] += share * @as(f32, @floatCast(e.duration)) * e.confidence;
    put(c, out, "key", if (harmony.key(whole)) |k| @floatFromInt(k) else -1);
}
/// The pitch of one voice, a value every `step` milliseconds. `midi` is zero
/// where no steady pitch can be heard. Returns how many values were written.
export fn ct_listen_pitch(mono: [*]const f32, frames: usize, low: f32, high: f32, gate: f32, step: u32, midi: [*]f32, sure: [*]f32, count: usize) usize {
    var arena = std.heap.ArenaAllocator.init(heap);
    defer arena.deinit();
    const c = detector.pitch(arena.allocator(), mono[0..frames], .{ .low = low, .high = high, .gate_db = gate, .step_ms = step }) catch return 0;
    const n = @min(count, c.values.len);
    for (midi[0..n], sure[0..n], c.values[0..n], c.weights[0..n]) |*m, *w, hz, weight| {
        m.* = if (hz > 0) sig.midi(hz) else 0;
        w.* = weight;
    }
    return n;
}
