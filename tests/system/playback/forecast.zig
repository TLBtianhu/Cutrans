//! Test the real desktop Stream with the public pending34 worker. A seek is
//! issued only *after* the worker has started, never after an arbitrary sleep.
const std = @import("std");
const host = @import("session");
const j = host.j;
const now = host.playback.now;
const Stream = host.frame_stream.Stream;
const Input = host.frame_stream.Input;

const Viewer = struct {
    a: j.A,
    session: *host.Session,
    space: j.S,
    picture: ?host.media.Image = null,
    stream: Stream = .{},
    in: Input = .{ .id = 0, .width = 64, .height = 32, .mode = .paused, .t = 0 },

    fn make(self: *Viewer, hue: i64, ephemeral: bool, delay: i64) !i64 {
        return self.create(hue, ephemeral, delay, "worker");
    }

    fn create(self: *Viewer, hue: i64, ephemeral: bool, delay: i64, mode: j.S) !i64 {
        var detail: ?j.S = null;
        const item = try self.session.call(self.a, "create", try j.obj(self.a, .{
            .space = j.string(self.space),
            .plugin = j.string("demo.tiles34"),
            .values = try j.obj(self.a, .{
                .hue = j.int(hue),
                .@"volatile" = j.V{ .bool = ephemeral },
                .delay = j.int(delay),
                .mode = j.string(mode),
            }),
        }), &detail);
        return j.id(try j.field(item, "id"));
    }

    fn update(self: *Viewer) !?f64 {
        const next = try self.stream.update(self.a, self.session, self.space, null, self.in, null) orelse return null;
        if (self.picture) |old| old.release();
        self.picture = next.image;
        self.stream.presented();
        return next.t;
    }

    fn exact(self: *Viewer, t: f64) !void {
        self.in.t = t;
        self.in.seek_serial += 1;
        const begin = now(self.session.io);
        while (true) {
            if (try self.update()) |result| {
                if (result != t or self.picture.?.rgba.len != 8192) return error.InvalidPicture;
                return;
            }
            if (now(self.session.io) - begin > 4_000_000_000) return error.NoFrame;
            try std.Io.sleep(self.session.io, .fromMilliseconds(1), .awake);
        }
    }

    fn waitCache(self: *Viewer, bytes: usize, predictions: u64) !host.frame_stream.Stats {
        // Reclaim runs on the owner, not the command thread. Don't submit
        // an update here: it would wake the very thread we need to test.
        const io = self.session.io;
        const start = now(io);
        while (now(io) - start < 3 * std.time.ns_per_s) {
            const stats = self.stream.stats();
            if (stats.bytes == bytes and stats.prefetched == predictions) return stats;
            try std.Io.sleep(io, .fromMilliseconds(1), .awake);
        }
        std.log.err("wanted {d} bytes, {d} predictions, got {f}", .{ bytes, predictions, std.json.fmt(self.stream.stats(), .{}) });
        return error.NoCacheTransition;
    }

    fn trim(self: *Viewer, level: j.S) !u64 {
        var detail: ?j.S = null;
        const time = now(self.session.io);
        const result = try self.session.call(self.a, "runtime.trim", try j.obj(self.a, .{ .level = j.string(level) }), &detail);
        if (!j.eq(try j.str(try j.field(result, "pressure"), "lastLevel"), level)) return error.UnexpectedLevel;
        return time;
    }

    fn pressured(self: *Viewer) !j.V {
        defer self.stream.deinit();
        const io = self.session.io;
        const slot = std.mem.alignForward(usize, 64 * 32 * 4, std.heap.pageSize());
        self.stream.config = .{ .idle_ms = 10, .depth = 1, .budget = slot * 2 };
        self.in = .{ .id = try self.make(98, false, 1), .width = 64, .height = 32, .mode = .paused, .t = 1 };
        try self.exact(1);
        const held = self.picture.?.retain();
        defer held.release();
        const expected = try self.a.dupe(u8, held.rgba);
        const before = try self.waitCache(slot * 2, 1);
        _ = try self.trim("warning");
        const warm = try self.waitCache(slot, 1);
        if (warm.wasted != 1 or warm.evictions != 1) return error.RetainedGuess;

        // Pause on another sample for many idle intervals. Explicit demand
        // and the ordered successor must still run during this same pause.
        try self.exact(4);
        try std.Io.sleep(io, .fromMilliseconds(100), .awake);
        const paused = self.stream.stats();
        if (paused.prefetched != 1) return error.GuessDuringPressure;
        self.in.mode = .playing;
        self.in.next_t = 11;
        try self.exact(10);
        const ordered = try self.waitCache(slot * 2, 2);
        if (ordered.scheduled != 1) return error.NoScheduledWork;
        const start = try self.trim("critical");
        const empty = try self.waitCache(0, 2);
        self.in.next_t = null;
        self.in.t = 11;
        const t = try self.update() orelse return error.LostSuccessor;
        const hit = self.stream.stats();
        if (t != 11 or hit.scheduled_hits != 1 or hit.renders != empty.renders) return error.RecomputedSuccessor;

        self.in.mode = .paused;
        try self.exact(1);
        const rebuilt = self.stream.stats();
        if (rebuilt.renders != hit.renders + 1 or held.block == self.picture.?.block or
            !std.mem.eql(u8, expected, held.rgba) or !std.mem.eql(u8, expected, self.picture.?.rgba))
            return error.BadRebuild;
        const rebuilt_bytes = self.picture.?.rgba.len;
        try std.Io.sleep(io, .fromMilliseconds(2100), .awake);
        try self.exact(5);
        const resumed = try self.waitCache(slot * 2, 3);
        if (resumed.scheduled != 1 or resumed.wasted != 1) return error.MissingRecovery;
        return j.obj(self.a, .{
            .beforeBytes = j.int(@intCast(before.bytes)),
            .warningBytes = j.int(@intCast(warm.bytes)),
            .discardedGuesses = j.int(@intCast(warm.wasted)),
            .newGuessesDuringPause = j.int(@intCast(paused.prefetched - warm.prefetched)),
            .criticalBytes = j.int(@intCast(empty.bytes)),
            .heldPixelBytes = j.int(@intCast(held.rgba.len)),
            .rebuiltPixelBytes = j.int(@intCast(rebuilt_bytes)),
            .scheduledHits = j.int(@intCast(hit.scheduled_hits)),
            .resumedBytes = j.int(@intCast(resumed.bytes)),
            .recoveryProbeNs = j.int(@intCast(now(io) - start)),
            .renders = j.int(@intCast(resumed.renders)),
            .prefetched = j.int(@intCast(resumed.prefetched)),
        });
    }

    // The texture may be fetched during a discarded layout pass. Do not
    // count that as a hit or speculate past it without a display receipt.
    fn withheld(self: *Viewer) !host.frame_stream.Stats {
        defer self.stream.deinit();
        self.in = .{ .id = try self.make(95, false, 1), .t = 2, .width = 64, .height = 32, .mode = .playing, .live_clock = true, .step = 0.04 };
        const io = self.session.io;
        for (0..3) |_| {
            const start = now(io);
            while (try self.update() == null) {
                if (now(io) - start > 2_000_000_000) return error.MissingDemand;
                try std.Io.sleep(io, .fromMilliseconds(1), .awake);
            }
            try std.Io.sleep(io, .fromMilliseconds(40), .awake);
            self.in.t += self.in.step;
        }
        const lease = try self.stream.update(self.a, self.session, self.space, null, self.in, null) orelse return error.MissingOffer;
        defer lease.image.release();
        if (!self.in.due(lease.t) or lease.t == self.in.t) return error.BadPrediction;
        const again = try self.stream.update(self.a, self.session, self.space, null, self.in, null) orelse return error.LostLease;
        defer again.image.release();
        if (again.image.block != lease.image.block or again.t != lease.t) return error.DuplicateLease;
        try std.Io.sleep(io, .fromMilliseconds(40), .awake);
        const before = self.stream.stats();
        if (before.deadline_hits != 0 or before.prefetched != 1 or before.wasted != 0 or before.displayed != 3) return error.UnearnedCredit;
        self.in.t += self.in.step;
        if (try self.update() != null) return error.PredictedPastUnconfirmedPicture;
        for (0..2000) |_| {
            if (try self.update() != null) break;
            try std.Io.sleep(io, .fromMilliseconds(1), .awake);
        } else return error.UnacknowledgedRetry;
        self.stream.presented();
        const after = self.stream.stats();
        if (after.unpresented != 1 or after.wasted != 1 or after.backoffs <= before.backoffs or after.displayed != 4 or after.held_ticks != before.held_ticks + 2) {
            std.log.err("Before {f}, after {f}", .{ std.json.fmt(before, .{}), std.json.fmt(after, .{}) });
            return error.BadPresentationFeedback;
        }
        return after;
    }

    fn waitActive(self: *Viewer, path: j.S, marker: j.S, wanted: usize) !u64 {
        const begin = now(self.session.io);
        while (now(self.session.io) - begin < 2_000_000_000) {
            const data = try std.Io.Dir.cwd().readFileAlloc(self.session.io, path, self.a, .limited(16384));
            if (std.mem.count(u8, data, marker) == wanted)
                return now(self.session.io) - begin;
            try std.Io.sleep(self.session.io, .fromMilliseconds(1), .awake);
        }
        return error.MissingWorker;
    }

    fn retries(self: *Viewer, log: j.S) !host.frame_stream.Stats {
        defer self.stream.deinit();
        self.in = .{ .id = try self.create(96, false, 50, "fail"), .width = 64, .height = 32, .t = 1 };
        if (try self.update() != null) return error.UnexpectedResult;
        _ = try self.waitActive(log, "96 paint ", 1);
        // Queue time 2 before the first failure, then issue time 3 after
        // observing the second. All three share one unchanged revision.
        for (2..4) |t| {
            self.in.t = @floatFromInt(t);
            if (try self.update() != null) return error.UnexpectedResult;
            _ = try self.waitActive(log, "96 paint ", t);
            for (0..2000) |_| {
                _ = self.update() catch |err| {
                    if (err != error.PluginFailed or std.mem.indexOf(u8, self.session.modules.diagnostic, "tile computation failed") == null) {
                        std.log.err("unexpected failure: {s}", .{self.session.modules.diagnostic});
                        return err;
                    }
                    break;
                };
                try std.Io.sleep(self.session.io, .fromMilliseconds(1), .awake);
            } else return error.MissingFailure;
        }
        const stats = self.stream.stats();
        if (stats.renders != 3 or stats.displayed != 0) return error.FailureMaskedNewTime;
        return stats;
    }

    fn deadline(self: *Viewer, delay_receipt: bool) !host.frame_stream.Stats {
        defer self.stream.deinit();
        const io = self.session.io;
        self.in = .{ .id = try self.make(97, false, 1), .width = 64, .height = 32, .t = 0, .step = 1 };
        // Three equal intervals predict the next sample 7/8 of a step ahead.
        if (!delay_receipt) try self.exact(2.875);
        self.in.mode = .playing;
        self.in.live_clock = true;
        for (0..3) |t| {
            self.in.t = @floatFromInt(t);
            for (0..2000) |_| {
                if (try self.stream.update(self.a, self.session, self.space, null, self.in, null)) |lease| {
                    defer lease.image.release();
                    if (t == 2 and delay_receipt) try std.Io.sleep(io, .fromMilliseconds(175), .awake);
                    self.stream.presented();
                    break;
                }
                try std.Io.sleep(io, .fromMilliseconds(1), .awake);
            } else return error.MissedClock;
            try std.Io.sleep(io, .fromMilliseconds(40), .awake);
        }
        if (!delay_receipt) {
            self.in.t = 3;
            const frame = try self.update() orelse return error.MissedDeadline;
            if (frame != 2.875) return error.InexactDeadline;
        }
        const stats = self.stream.stats();
        if (delay_receipt) {
            if (stats.slow_intervals == 0 or stats.deadline_offers != 0 or stats.prefetched != 0) return error.StaleForecast;
        } else if (stats.deadline_hits != 1 or stats.shared_hits != 1 or stats.prefetch_hits != 0 or stats.hits != 1) return error.DoubleCredit;
        return stats;
    }

    fn quantized(self: *Viewer, prefetch: bool, clock: enum { alternating, drifting, jitter }) !host.frame_stream.Stats {
        self.stream.config.prefetch = prefetch;
        defer self.stream.deinit();
        self.in = .{ .id = try self.make(94, false, 1), .t = 32, .width = 64, .height = 32, .mode = .playing, .live_clock = true, .step = 0 };
        const start = now(self.session.io);
        var samples: u64 = 0;
        var shown: f64 = -1;
        const ticks: usize = if (clock != .alternating) 240 else 60;
        for (0..ticks) |i| {
            if (i != 0) {
                // A 60 Hz display gets 800 audio samples per refresh, but
                // only complete 557-sample blocks advance the device clock.
                // Unlike strict alternation this produces periodic slips.
                const elapsed = switch (clock) {
                    .alternating => samples + (if (i % 2 == 1) @as(u64, 557) else 1114),
                    .drifting => i * 800,
                    .jitter => i * 800 + (i * 53 + i * i * 71) % 184,
                };
                samples = elapsed / 557 * 557;
                const at = start + elapsed * std.time.ns_per_s / 48000;
                const tick = now(self.session.io);
                if (tick < at) try std.Io.sleep(self.session.io, .fromNanoseconds(at - tick), .awake);
                const t = 32 + @as(f64, @floatFromInt(samples)) / 48000.0;
                self.in.step = t - self.in.t;
                self.in.t = t;
            }
            if (try self.update()) |frame| {
                if (frame > self.in.t or frame < shown) return error.FutureOrRegressed;
                shown = frame;
            }
        }
        const stats = self.stream.stats();
        if (stats.visible_ticks + stats.blank_ticks != ticks or stats.cadence_matches == 0) return error.IncompleteMeasurement;
        if (prefetch and stats.deadline_hits == 0) return error.NoQuantizedForecast;
        if (!prefetch and stats.prefetched > 0) return error.UnexpectedForecast;
        return stats;
    }
};

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    const log = init.environ_map.get("CT_PENDING_TEST_LOG") orelse return error.MissingProbe;
    var session = try host.Session.init(init.io, a, try host.paths.profile(init), try host.paths.runtime(init));
    defer session.deinit();
    var detail: ?j.S = null;
    _ = try session.call(a, "install", try j.obj(a, .{ .path = j.string(args[1]) }), &detail);
    const space = try j.str(try session.call(a, "blank", j.empty, &detail), "space");
    var view = Viewer{ .a = a, .session = &session, .space = space };
    defer if (view.picture) |old| old.release();
    defer view.stream.deinit();
    if (args.len == 3 and j.eq(args[2], "--pressure-only")) {
        const result = try view.pressured();
        return std.Io.File.stdout().writeStreamingAll(init.io, try std.json.Stringify.valueAlloc(a, .{ .pressure = result }, .{}));
    }
    view.stream.config = .{ .idle_ms = 10, .budget = std.mem.alignForward(usize, 64 * 32 * 4, std.heap.pageSize()) * 2 };
    view.in.id = try view.make(91, true, 1);
    for ([_]f64{ 3, 4, 3 }) |t| try view.exact(t);
    try std.Io.sleep(init.io, .fromMilliseconds(60), .awake);
    const e = view.stream.stats();
    if (e.transient != 3 or e.hits != 0 or e.prefetched != 0 or e.bytes != 0) return error.UnexpectedCaching;
    view.in.id = try view.make(92, false, 1);
    view.in.mode = .manual;
    try view.exact(3);
    const held = view.picture.?.retain();
    defer held.release();
    const expected = try a.dupe(u8, held.rgba);
    try view.exact(4);
    try view.exact(3);
    if (view.picture.?.block != held.block or view.picture.?.rgba.ptr != held.rgba.ptr) return error.CopiedOnHit;
    for ([_]f64{ 5, 6, 7 }) |t| try view.exact(t);
    const normal = view.stream.stats();
    if (normal.hits != 1 or normal.shared_hits != 1 or normal.evictions != 3 or normal.bytes != view.stream.config.budget)
        return error.UnexpectedAdmission;
    view.in.id = try view.make(93, false, 2000);
    view.in.t = 9;
    if (try view.update() != null) return error.PrematurePicture;
    _ = try view.waitActive(log, "93 paint ", 1);
    view.in.t = 10;
    view.in.seek_serial += 1;
    if (try view.update() != null) return error.StalePicture;
    const seek_wait_ns = try view.waitActive(log, "93 paint ", 2);
    const start = now(init.io);
    view.stream.deinit();
    const close_ns = now(init.io) - start;
    if (seek_wait_ns > 1_000_000_000 or close_ns > 1_000_000_000) return error.CancellationDelayed;
    if (!std.mem.eql(u8, expected, held.rgba)) return error.LeaseCorruptedAfterClose;
    const row = try std.json.Stringify.valueAlloc(a, .{
        .uncacheable = e,
        .including_manual = normal,
        .lease_retained_after_close = held.rgba.len,
        .failures = try view.retries(log),
        .withheld = try view.withheld(),
        .cached_deadline = try view.deadline(false),
        .delayed_receipt = try view.deadline(true),
        .seek_to_new_worker_ns = seek_wait_ns,
        .close_ns = close_ns,
        .alternating_blocks_demand = try view.quantized(false, .alternating),
        .alternating_blocks_predict = try view.quantized(true, .alternating),
        .drifting_blocks_demand = try view.quantized(false, .drifting),
        .drifting_blocks_predict = try view.quantized(true, .drifting),
        .jitter_blocks_demand = try view.quantized(false, .jitter),
        .jitter_blocks_predict = try view.quantized(true, .jitter),
        .pressure = try view.pressured(),
    }, .{});
    try std.Io.File.stdout().writeStreamingAll(init.io, row);
}
