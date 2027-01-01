//! Keep the cadence, probes, and cold/steady boundary of timing88.
//! Correctness drills run in a separate process from the timed trials.
const std = @import("std");
const host = @import("session");
const j = host.j;
const now = host.playback.now;
const sec = std.time.ns_per_s;
const Stream = host.frame_stream.Stream;
const Input = host.frame_stream.Input;
const Delivery = host.frame_stream.Delivery;
const Row = struct { issued: u64, delivered: u64, target: u64, deadline: u64 };
const probes = [_]usize{ 0, 36, 60, 119 };

fn sample(tick: usize) f64 {
    return @as(f64, @floatFromInt(tick)) / 30;
}

fn digest(image: host.media.Image) [64]u8 {
    var hash: [32]u8 = undefined;
    std.crypto.hash.sha2.Sha256.hash(image.rgba, &hash, .{});
    return std.fmt.bytesToHex(hash, .lower);
}

fn wait(io: std.Io, start: u64) !void {
    if (now(io) - start > 5 * sec) return error.Timeout;
    try std.Io.sleep(io, .fromNanoseconds(50_000), .awake);
}

fn prepare(arena: *std.heap.ArenaAllocator, s: *host.Session, space: j.S, input: Input, stream: *Stream) !u64 {
    const start = now(s.io);
    while (true) {
        _ = arena.reset(.retain_capacity);
        if (try stream.prepare(arena.allocator(), s, space, null, input, null)) break;
        try wait(s.io, start);
    }
    const ready = now(s.io);
    const before = stream.stats();
    if (before.displayed != 0 or before.requests != 1 or before.renders != 1) return error.PrematureConsumption;
    return ready - start;
}

fn probe(a: j.A, s: *host.Session, space: j.S, input: Input, stream: *Stream) !Delivery {
    const start = now(s.io);
    while (true) {
        if (try stream.update(a, s, space, null, input, null)) |frame| {
            if (frame.t != input.t) return error.WrongSample;
            stream.presented();
            return frame;
        }
        try wait(s.io, start);
    }
}

fn edit(a: j.A, s: *host.Session, space: j.S, id: i64, path: j.S, value: j.V) !void {
    var patches = std.json.Array.init(a);
    try patches.append(try j.obj(a, .{ .op = j.string("replace"), .path = j.string(path), .value = value }));
    var detail: ?j.S = null;
    _ = try s.call(a, "patch", try j.obj(a, .{
        .space = j.string(space),
        .id = j.int(id),
        .patches = j.V{ .array = patches },
    }), &detail);
}

fn scheduled(io: std.Io, stream: *Stream, n: usize) !void {
    const start = now(io);
    while (stream.stats().scheduled < n) try wait(io, start);
}

// Hold a worker inside the second conversion. This barrier makes joining
// and cancelling reproducible even if the codec is faster than the client.
const Barrier = struct {
    var entered: std.atomic.Value(bool) = .init(false);
    var proceed: std.atomic.Value(bool) = .init(false);
    var count: usize = 0;

    fn convert(dst: []u8, src: []const u8) void {
        count += 1;
        if (count == 2) {
            entered.store(true, .release);
            while (!proceed.load(.acquire)) std.Thread.yield() catch std.atomic.spinLoopHint();
        }
        @memcpy(dst, src);
    }
};

fn overlap(a: j.A, s: *host.Session, space: j.S, id: i64, seek: bool) !host.frame_stream.Stats {
    var stream: Stream = .{};
    defer stream.deinit();
    Barrier.count = 0;
    Barrier.entered.store(false, .release);
    Barrier.proceed.store(false, .release);
    defer Barrier.proceed.store(true, .release);
    var input = Input{ .id = id, .width = 512, .height = 288, .mode = .playing, .t = 0, .next_t = sample(1) };
    if (try stream.update(a, s, space, null, input, Barrier.convert) != null) return error.UnexpectedInitialDelivery;
    const first = try probe(a, s, space, input, &stream);
    first.image.release();
    const start = now(s.io);
    while (!Barrier.entered.load(.acquire)) try wait(s.io, start);
    input.next_t = null;
    input.step = 0;
    input.t = sample(if (seek) 45 else 1);
    if (seek) input.seek_serial += 1;
    if (try stream.update(a, s, space, null, input, Barrier.convert) != null) return error.PrematureDelivery;
    Barrier.proceed.store(true, .release);
    const last = try probe(a, s, space, input, &stream);
    defer last.image.release();
    const stats = stream.stats();
    if (stats.scheduled != 1 or stats.displayed != 2 or stats.requests != 2) return error.DuplicateRequest;
    if (seek) {
        if (stats.cancelled != 1 or stats.scheduled_hits != 0 or stats.renders != 2) return error.SeekWasNotCancelled;
    } else if (stats.scheduled_joined != 1 or stats.scheduled_hits != 1 or stats.renders != 1) return error.MissedJoin;
    return stats;
}

fn check(a: j.A, s: *host.Session, space: j.S, root: Input) !void {
    var input = root;
    var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer arena.deinit();
    var stream: Stream = .{ .config = .{ .budget = 3840 * 2160 * 4 } };
    defer stream.deinit();
    var oracle: Stream = .{ .config = .{ .budget = 0, .prefetch = false } };
    defer oracle.deinit();
    input.next_t = sample(1);
    const prepare_ns = try prepare(&arena, s, space, input, &stream);
    const first = try probe(a, s, space, input, &stream);
    defer first.image.release();
    const first_sha = digest(first.image);
    try scheduled(s.io, &stream, 1);
    try edit(a, s, space, root.id, "/note", j.string("ignored"));
    input.t = sample(1);
    input.next_t = sample(2);
    const reused = try stream.update(a, s, space, null, input, null) orelse return error.ExpectedReadyOffer;
    defer reused.image.release();
    if (reused.t != input.t or reused.revision <= first.revision or stream.stats().scheduled_hits != 0) return error.IncorrectReceipt;
    stream.presented();
    stream.presented();
    if (stream.stats().scheduled_hits != 1 or stream.stats().reused != 1) return error.DoubleConsumption;
    try scheduled(s.io, &stream, 2);
    try edit(a, s, space, root.id, "/amount", j.int(4));
    input.t = sample(2);
    input.next_t = sample(3);
    const changed = try probe(a, s, space, input, &stream);
    defer changed.image.release();
    const exact = try probe(a, s, space, input, &oracle);
    defer exact.image.release();
    if (stream.stats().scheduled_hits != 1 or !std.mem.eql(u8, changed.image.rgba, exact.image.rgba)) return error.StaleEdits;
    try scheduled(s.io, &stream, 3);
    // Skip a prepared neighbor without a seek notification.
    input.t = sample(47);
    input.next_t = sample(48);
    const skipped = try probe(a, s, space, input, &stream);
    defer skipped.image.release();
    const direct = try probe(a, s, space, input, &oracle);
    defer direct.image.release();
    if (!std.mem.eql(u8, skipped.image.rgba, direct.image.rgba)) return error.StaleAdvance;
    try scheduled(s.io, &stream, 4);
    input.mode = .paused;
    input.next_t = null;
    input.step = 0;
    const paused = try probe(a, s, space, input, &stream);
    defer paused.image.release();
    if (!std.mem.eql(u8, paused.image.rgba, skipped.image.rgba)) return error.StalePause;
    try std.Io.sleep(s.io, .fromMilliseconds(140), .awake);
    if (stream.stats().scheduled != 4) return error.AdvancedWhilePaused;
    input.mode = .playing;
    input.live_clock = true;
    input.seek_serial += 1;
    input.t = sample(68);
    input.next_t = sample(69);
    input.step = sample(1);
    const after_seek = try probe(a, s, space, input, &stream);
    after_seek.image.release();
    try scheduled(s.io, &stream, 5);
    input.t = sample(69);
    input.next_t = sample(70);
    const on_tick = try stream.update(a, s, space, null, input, null) orelse return error.LostRefresh;
    on_tick.image.release();
    stream.presented();
    if (on_tick.t != input.t or stream.stats().scheduled_hits != 2) return error.WrongRefresh;
    const stats = stream.stats();
    stream.cancel();
    stream.deinit();
    if (!std.mem.eql(u8, &first_sha, &digest(first.image))) return error.FreedLease;
    const join_case = try overlap(a, s, space, root.id, false);
    const cancel_case = try overlap(a, s, space, root.id, true);
    try std.Io.File.stdout().writeStreamingAll(s.io, try std.json.Stringify.valueAlloc(a, .{
        .join_case = join_case,
        .cancel_case = cancel_case,
        .prepare_ns = prepare_ns,
        .stats = stats,
        .held_sha = &first_sha,
        .edited_sha = &digest(changed.image),
        .seek_sha = &digest(skipped.image),
    }, .{}));
}

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    const io = init.io;
    var s = try host.Session.init(io, a, try host.paths.profile(init), try host.paths.runtime(init));
    defer s.deinit();
    var detail: ?j.S = null;
    const space = try j.str(try s.call(a, "open", try j.obj(a, .{ .environment = j.string("video") }), &detail), "space");
    var stream: Stream = .{};
    defer stream.deinit();
    const mode = args[1];
    const prepared = j.eq(mode, "prepared") or j.eq(mode, "prepared-demand");
    const ordered = prepared or j.eq(mode, "ordered");
    const demand = j.eq(mode, "demand") or j.eq(mode, "prepared-demand");
    stream.config.prefetch = !demand and !j.eq(mode, "cache");
    stream.config.budget = if (demand) 0 else 64 * 1024 * 1024;
    var input = Input{ .id = try std.fmt.parseInt(i64, args[2], 10), .t = 0, .width = 3840, .height = 2160, .mode = .playing, .step = sample(1) };
    if (j.eq(mode, "check")) return check(a, &s, space, input);
    var shown: ?host.media.Image = null;
    defer if (shown) |*image| image.release();
    var captured: [probes.len]?host.media.Image = @splat(null);
    defer for (&captured) |*p| if (p.*) |*image| image.release();
    var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer arena.deinit();
    var timing: [120]Row = undefined;
    var starts: [2]u64 = undefined;
    if (ordered) input.next_t = sample(1);
    const prepare_ns = if (prepared) try prepare(&arena, &s, space, input, &stream) else 0;
    for (0..2) |phase| {
        const start = now(io);
        starts[phase] = start;
        for (0..60) |i| {
            const tick = phase * 60 + i;
            input.t = sample(tick);
            if (ordered) {
                input.next_t = if (tick < 119) sample(tick + 1) else null;
                if (input.next_t == null) input.step = 0;
            }
            const target = start + i * sec / 30;
            const stamp = now(io);
            if (stamp < target) try std.Io.sleep(io, .fromNanoseconds(target - stamp), .awake);
            const issued = now(io);
            while (true) {
                _ = arena.reset(.retain_capacity);
                if (try stream.update(arena.allocator(), &s, space, null, input, null)) |frame| {
                    if (shown) |*old| old.release();
                    shown = frame.image;
                    stream.presented();
                    const done = now(io);
                    if (frame.t != input.t or frame.image.rgba.len != 3840 * 2160 * 4) return error.WrongSample;
                    timing[tick] = .{ .issued = issued, .delivered = done, .target = target, .deadline = start + (i + 1) * sec / 30 };
                    for (probes, 0..) |index, k| {
                        if (index == tick) captured[k] = frame.image.retain();
                    }
                    break;
                }
                try wait(io, issued);
            }
        }
    }
    const counts = stream.stats();
    if (counts.displayed != 120 or counts.requests != 120 or counts.peak_bytes > stream.config.budget) return error.IncorrectBudgetOrReceipts;
    if (ordered and !demand and (counts.scheduled == 0 or counts.scheduled != counts.scheduled_hits or counts.renders + counts.prefetched != 120)) return error.MissedSuccessor;
    var digests: [probes.len]j.S = undefined;
    for (captured, 0..) |p, k| digests[k] = try a.dupe(u8, &digest(p.?));
    try std.Io.File.stdout().writeStreamingAll(io, try std.json.Stringify.valueAlloc(a, .{
        .rows = timing,
        .starts = starts,
        .prepare_ns = prepare_ns,
        .probes = probes,
        .digests = digests,
        .counters = counts,
    }, .{}));
}
