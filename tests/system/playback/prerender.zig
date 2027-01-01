//! A repeatable wall-clock schedule for the same Stream used by the desktop.
//! prerender.py checks these complete RGBA hashes against MCP independently.
const std = @import("std");
const host = @import("session");
const j = host.j;
const now = host.playback.now;
const Input = host.frame_stream.Input;
const Stream = host.frame_stream.Stream;
const sec = std.time.ns_per_s;

fn residentBytes() !u64 {
    var info: std.c.mach_task_basic_info = undefined;
    var count = std.c.MACH.TASK.BASIC.INFO_COUNT;
    if (std.c.task_info(std.c.mach_task_self(), std.c.MACH.TASK.BASIC.INFO, @ptrCast(&info), &count) != 0)
        return error.TaskInfoFailed;
    return info.resident_size;
}

const Player = struct {
    p: j.A,
    s: *host.Session,
    space: j.S,
    source: i64,
    input: Input,
    stream: Stream = .{},
    picture: ?host.media.Image = null,
    digest_ns: u64 = 0,
    samples: std.ArrayList(Sample) = .empty,
    clock: std.ArrayList(Refresh) = .empty,

    const Refresh = struct { t: f64, refresh: ?f64, rgba: ?j.S, submit_ns: u64 };
    const Sample = struct {
        name: j.S,
        tick: u32,
        width: u32,
        height: u32,
        wait_ns: u64,
        late_ns: u64,
        resident_bytes: u64,
        rgba: j.S,
        counters: host.frame_stream.Stats,
    };

    fn edit(b: *Player, id: i64, path: j.S, value: j.V) !void {
        var changes = std.json.Array.init(b.p);
        try changes.append(try j.obj(b.p, .{ .op = j.string("replace"), .path = j.string(path), .value = value }));
        var detail: ?j.S = null;
        errdefer if (detail) |d| std.log.err("patch {s}: {s}", .{ path, d });
        _ = try b.s.call(b.p, "patch", try j.obj(b.p, .{
            .space = j.string(b.space),
            .id = j.int(id),
            .patches = j.V{ .array = changes },
        }), &detail);
    }

    fn submit(b: *Player, a: j.A) !?f64 {
        const next = try b.stream.update(a, b.s, b.space, null, b.input, null) orelse return null;
        if (b.picture) |*old| old.release();
        b.picture = next.image;
        b.stream.presented();
        return next.t;
    }

    fn digest(b: *Player) !j.S {
        const pixels = b.picture.?.rgba;
        if (pixels.len != 4 * b.input.width * b.input.height) return error.WrongSize;
        const start = now(b.s.io);
        defer b.digest_ns += now(b.s.io) - start;
        var hash: [32]u8 = undefined;
        std.crypto.hash.sha2.Sha256.hash(pixels, &hash, .{});
        return try b.p.dupe(u8, &std.fmt.bytesToHex(hash, .lower));
    }

    // Deliberately leave a finished picture in the delivery slot. A later
    // exact demand in the same direction must reject it even without a seek.
    // Run separately to leave the timing and resident-set baseline untouched.
    fn overlap(b: *Player) !void {
        b.stream.config = .{ .budget = 0, .prefetch = false };
        const io = b.s.io;
        for ([_]u32{ 2, 4, 5 }, 0..) |tick, idx| {
            b.input.mode = if (idx == 0) .manual else .playing;
            b.input.step = if (idx == 2) -1.0 / 30.0 else 1.0 / 30.0;
            b.input.t = @as(f64, @floatFromInt(if (idx == 2) tick + 1 else tick - 1)) / 30;
            const prior = b.stream.stats().renders;
            if (try b.submit(b.p) != null) return error.UnexpectedDelivery;
            const start = now(io);
            while (b.stream.stats().renders <= prior) {
                if (now(io) - start > 5 * sec) return error.MissingPendingPicture;
                try std.Io.sleep(io, .fromMilliseconds(1), .awake);
            }
            try b.sample("overlap", tick, null);
            if (b.stream.stats().cancelled != idx + 1) return error.DidNotRetireStale;
        }
        const retired = b.stream.stats().cancelled;
        b.stream.deinit();
        // Mirror the canvas after it has paused. Make the budget hold two
        // images at either tested size, keep idle prediction enabled, and
        // linger after re-visiting the same short sequence of seek targets.
        b.stream.config = .{ .budget = 2 * 4 * b.input.width * b.input.height, .idle_ms = 350 };
        b.input.mode = .paused;
        b.input.step = 1.0 / 30.0;
        for (0..2) |_| {
            for (1..6) |tick| {
                b.input.seek_serial += 1;
                try b.sample("paused", @intCast(tick), null);
            }
        }
        const before = b.stream.stats();
        try std.Io.sleep(io, .fromMilliseconds(500), .awake);
        const after = b.stream.stats();
        if (after.hits != 2 or after.cycle_kept != 3 or before.prefetched != after.prefetched or
            after.evictions != b.samples.items[7].counters.evictions) return error.LostResidentSubset;
        const report = try std.json.Stringify.valueAlloc(b.p, .{
            .photos = b.samples.items[0..3],
            .retired = retired,
            .paused = b.samples.items[3..],
            .settled = after,
        }, .{});
        try std.Io.File.stdout().writeStreamingAll(io, report);
    }

    // In contrast to sample(), submit exactly once per refresh and never
    // wait for completion. Supply a repeatable clock with nonuniform deltas.
    fn refresh(b: *Player) !void {
        const io = b.s.io;
        b.input.mode = .playing;
        b.input.live_clock = true;
        b.input.step = 0;
        b.input.seek_serial += 1;
        const start = now(io);
        var shown: f64 = -1;
        for (0..36) |i| {
            const offset = i * sec / 30 + ((i * 11) % 5) * 600_000;
            const n = now(io);
            if (start + offset > n) try std.Io.sleep(io, .fromNanoseconds(start + offset - n), .awake);
            const t = 0.5 + @as(f64, @floatFromInt(offset)) / 1e9;
            if (i != 0) b.input.step = t - b.input.t;
            b.input.t = t;
            const begin = now(io);
            const next = try b.submit(b.p);
            const end = now(io);
            if (next) |displayed| {
                if (displayed < shown or displayed > t) return error.InvalidLivePosition;
                shown = displayed;
            }
            try b.clock.append(b.p, .{ .t = t, .refresh = next, .rgba = if (next != null) try b.digest() else null, .submit_ns = end - begin });
        }
    }

    // Hashing, telemetry and sleeping until the next frame are outside the
    // request-to-delivery interval. Do not sleep unconditionally on a hit.
    fn sample(b: *Player, name: j.S, tick: u32, scheduled: ?u64) !void {
        var arena: std.heap.ArenaAllocator = .init(std.heap.page_allocator);
        defer arena.deinit();
        const io = b.s.io;
        b.input.t = @as(f64, @floatFromInt(tick)) / 30;
        if (scheduled) |target| {
            const n = now(io);
            if (n < target) try std.Io.sleep(io, .fromNanoseconds(target - n), .awake);
        }
        const begin = now(io);
        while (true) {
            _ = arena.reset(.retain_capacity);
            if (try b.submit(arena.allocator())) |delivered| {
                const end = now(io);
                if (delivered != b.input.t) {
                    std.log.err("{s} expected {d}, got {d}", .{ name, b.input.t, delivered });
                    return error.UnexpectedFrameTime;
                }
                try b.samples.append(b.p, .{
                    .name = name,
                    .tick = tick,
                    .width = b.input.width,
                    .height = b.input.height,
                    .wait_ns = end - begin,
                    .resident_bytes = try residentBytes(),
                    .late_ns = if (scheduled) |target| end -| target else 0,
                    .rgba = try b.digest(),
                    .counters = b.stream.stats(),
                });
                return;
            }
            if (now(io) - begin > 5 * sec) {
                std.log.err("waited for {s} tick {d}", .{ name, tick });
                return error.NoPicture;
            }
            try std.Io.sleep(io, .fromNanoseconds(50_000), .awake);
        }
    }

    fn run(b: *Player) !void {
        const io = b.s.io;
        b.input.mode = .playing;
        try b.sample("first", 0, null);
        const forward = now(io);
        for (1..37) |i| try b.sample("forward", @intCast(i), forward + (i * sec) / 30);
        b.input.seek_serial += 1;
        b.input.mode = .paused;
        try b.sample("park", 60, null);
        try std.Io.sleep(io, .fromMilliseconds(450), .awake);
        for ([_]u32{ 61, 59, 62, 58 }) |i| try b.sample("near", i, null);

        b.input.mode = .manual;
        for (0..4) |lap| {
            b.input.seek_serial += 1;
            for (44..49) |i| try b.sample(if (lap == 0) "fill" else "loop", @intCast(i), null);
        }
        b.input.mode = .playing;
        b.input.seek_serial += 1;
        b.input.step = -1.0 / 30.0;
        try b.sample("reverseStart", 90, null);
        const reverse = now(io);
        for (1..19) |i| try b.sample("reverse", @intCast(90 - i), reverse + (i * sec) / 30);

        b.input.mode = .paused;
        b.input.step = 1.0 / 30.0;
        for ([_]u32{ 14, 81, 30, 105, 42, 67 }) |i| {
            b.input.seek_serial += 1;
            try b.sample("seek", i, null);
        }
        // A superseded request is not allowed to overwrite the last seek.
        for (0..48) |i| {
            b.input.seek_serial += 1;
            b.input.t = @as(f64, @floatFromInt((i * 37) % 110)) / 30;
            if (try b.submit(b.p)) |v| if (v != b.input.t) return error.SupersededFrame;
            try std.Io.sleep(io, .fromNanoseconds(200_000), .awake);
        }
        b.input.seek_serial += 1;
        try b.sample("scrubEnd", 86, null);
        b.stream.cancel();
        b.input.mode = .manual;
        try b.sample("reopen", 86, null);
        try b.sample("base", 49, null);
        try b.edit(b.input.id, "/note", j.string("no effect"));
        try b.sample("unrelated", 49, null);
        try b.edit(b.input.id, "/amount", j.int(4));
        try b.sample("local", 49, null);
        try b.edit(b.source, "/offset", .{ .float = 0.1 });
        try b.sample("upstream", 49, null);
        b.input.width /= 2;
        b.input.height /= 2;
        try b.sample("resize", 49, null);
    }
};

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    if (args.len != 6) return error.Usage;
    var s = try host.Session.init(init.io, a, try host.paths.profile(init), try host.paths.runtime(init));
    defer s.deinit();
    var detail: ?j.S = null;
    errdefer if (detail) |d| std.log.err("{s}", .{d});
    const space = try j.str(try s.call(a, "open", try j.obj(a, .{ .environment = j.string("video") }), &detail), "space");
    var b: Player = .{
        .p = a,
        .s = &s,
        .space = space,
        .source = try std.fmt.parseInt(i64, args[2], 10),
        .input = .{ .id = try std.fmt.parseInt(i64, args[3], 10), .t = 0, .width = try std.fmt.parseInt(u32, args[4], 10), .height = try std.fmt.parseInt(u32, args[5], 10) },
    };
    defer if (b.picture) |*old| old.release();
    defer b.stream.deinit();
    if (j.eq(args[1], "overlap")) return b.overlap();
    b.stream.config.prefetch = j.eq(args[1], "predict");
    b.stream.config.budget = if (j.eq(args[1], "demand")) 0 else 64 * 1024 * 1024;
    const begin = now(init.io);
    try b.run();
    const elapsed = now(init.io) - begin;
    const exact = b.stream.stats();
    const digest_ns = b.digest_ns;
    b.input.width *= 2;
    b.input.height *= 2;
    try b.refresh();
    const total = b.stream.stats();
    const during = try residentBytes();
    b.stream.cancel();
    try std.Io.sleep(init.io, .fromMilliseconds(500), .awake);
    const after_cancel = try residentBytes();
    const remaining = b.stream.stats().bytes;
    b.stream.deinit();
    try std.Io.sleep(init.io, .fromMilliseconds(500), .awake);
    const after_close = try residentBytes();
    // The session (including any shared projection cache) and displayed
    // RGBA in the caller are still alive for both of these readings.
    const result = try std.json.Stringify.valueAlloc(a, .{
        .samples = b.samples.items,
        .elapsed_ns = elapsed,
        .digest_ns = digest_ns,
        .live_digest_ns = b.digest_ns - digest_ns,
        .counters = exact,
        .clock = b.clock.items,
        .total = total,
        .release = .{
            .live_rss = during,
            .cancel_rss = after_cancel,
            .cancel_cache_bytes = remaining,
            .deinit_rss = after_close,
        },
    }, .{});
    try std.Io.File.stdout().writeStreamingAll(init.io, result);
}
