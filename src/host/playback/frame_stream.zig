//! A canvas submits the current clock position and optionally its successor.
//! Only the session thread reads the live registry and store. The worker owns
//! the pinned source, graph, plugin cache and conversion of each image.
const std = @import("std");
const j = @import("../values.zig");
const eval = @import("../evaluation/evaluate.zig");
const results = @import("../evaluation/projection_cache.zig");
const Lane = @import("warm.zig").Lane;
const renderer = @import("render_audio.zig");
const Reads = @import("../editing/reads.zig").Reads;
const Modules = @import("../registry/modules.zig").Modules;
const equal = @import("../editing/merge.zig").equal;
const Snapshot = renderer.Snapshot;
const heap = std.heap.c_allocator;
const Image = eval.media.Image;
const Convert = ?*const fn ([]u8, []const u8) void;

const planner = @import("frame_plan.zig");
pub const Config = planner.Config;
pub const Input = planner.Input;
pub const Stats = planner.Stats;

/// One owned lease, independent of the worker, cache and presentation
/// receipt. The caller releases image after its final use.
pub const Delivery = struct {
    t: f64,
    revision: i64,
    image: Image,
};

fn now(io: std.Io) u64 {
    return @intCast(std.Io.Timestamp.now(io, .awake).toNanoseconds());
}

// Every frame has its own read evidence. It includes reads inherited by
// reusing state, even if the state is evicted before the picture is shown.
const Trace = struct {
    arena: std.heap.ArenaAllocator = .init(heap),
    refs: std.atomic.Value(usize) = .init(1),
    snapshot: *Snapshot,
    reads: Reads,
    // A player or an optional attachment can change without a CUT edit.
    // Names and digests borrow from this trace's immutable read evidence.
    bindings: j.V = j.empty,

    fn seal(trace: *Trace) !void {
        for (trace.reads.inputs.values()) |input| {
            if (input.kind == .package)
                try trace.bindings.object.put(trace.arena.allocator(), input.path, input.params);
        }
    }

    fn bound(trace: *const Trace, modules: *const Modules) bool {
        const names = trace.bindings.object;
        for (names.keys(), names.values()) |name, saved| {
            const current: j.V = if (modules.digest(name)) |d| j.string(d) else .null;
            if (!equal(current, saved)) return false;
        }
        return true;
    }

    fn create(snapshot: *Snapshot, modules: *Modules) !*Trace {
        const trace = try heap.create(Trace);
        trace.* = .{ .snapshot = snapshot.retain(), .reads = undefined };
        trace.reads = .{ .a = trace.arena.allocator(), .base = snapshot.value, .pinned = snapshot, .id = 0, .modules = modules };
        return trace;
    }

    fn release(trace: *Trace) void {
        if (trace.refs.fetchSub(1, .acq_rel) != 1) return;
        trace.snapshot.release();
        trace.arena.deinit();
        heap.destroy(trace);
    }
};

// Only immutable evidence crosses threads. The original module registry
// may be gone; verification uses the receiving owner's current modules.
const Frame = struct {
    t: f64,
    trace: *Trace,
    image: Image,
    ephemeral: bool = false,
    cached: bool = false,
    forecast: bool = false,
    deadline: bool = false,
    scheduled: bool = false,

    fn retain(self: Frame) Frame {
        _ = self.trace.refs.fetchAdd(1, .monotonic);
        var copy = self;
        copy.image = self.image.retain();
        return copy;
    }

    fn deinit(frame: *Frame) void {
        frame.image.release();
        frame.trace.release();
    }

    fn matches(frame: Frame, a: j.A, snapshot: *Snapshot, modules: *Modules) bool {
        if (frame.trace.snapshot == snapshot) return frame.trace.bound(modules);
        // Equal revision numbers alone cannot establish snapshot identity.
        if (equal(frame.trace.snapshot.value.object.get("revision").?, snapshot.value.object.get("revision").?)) return false;
        // Verification runs on the session thread. Never borrow the worker's
        // module registry or follow its mutable cache across this boundary.
        var reads = frame.trace.reads;
        reads.modules = modules;
        reads.a = a;
        var detail: ?j.S = null;
        reads.verify(a, snapshot.value, &detail) catch return false;
        return true;
    }
};

const Source = struct {
    snapshot: *Snapshot,
    registry: *renderer.Registry,
    cache_sources: bool,
    lane: Lane = .{},
    // Each source and its decoder lane are worker-owned.
    fn advance(s: *Source, next: *Snapshot) void {
        s.snapshot.release();
        s.snapshot = next;
    }

    fn deinit(s: *Source) void {
        s.lane.deinit();
        s.registry.destroy();
        s.snapshot.release();
    }

    fn render(s: *Source, a: j.A, input: Input, speculative: bool, scheduled: bool, convert: Convert, detail: *?j.S, cancel: *const std.atomic.Value(bool)) !Frame {
        const trace = try Trace.create(s.snapshot, &s.registry.modules);
        errdefer trace.release();
        errdefer s.lane.clear();
        var raw: eval.media.Raw = .{};
        defer raw.deinit();
        var graph = eval.Graph{
            // Keep the scheduling hint off the semantic request. A scheduled
            // successor has no next_t of its own but belongs to the same run.
            .access = if (scheduled or input.ordered()) .sequence else if (speculative) .predicted else .single,
            .a = a,
            .modules = &s.registry.modules,
            .snapshot = s.snapshot.value,
            .pinned = s.snapshot,
            .detail = detail,
            .raw = &raw,
            .cancel = cancel,
            .warm = &s.lane,
            // A free-running clock rarely asks for the same floating point
            // time twice. Avoid flushing useful edit-time results for it.
            // Predicted neighbours keep only their completed pictures.
            .sharing = if (s.cache_sources and !input.live_clock and !speculative) .upstream else .off,
            .scope = eval.Scope.tracking(&trace.reads),
        };
        defer graph.deinit();
        var req = try j.obj(a, .{
            .width = j.int(input.width),
            .height = j.int(input.height),
        });
        if (try graph.accepts(input.id, "t")) try req.object.put(a, "t", j.V{ .float = input.t });
        if (input.image_only) try req.object.put(a, "signal", j.string("image"));
        const player = s.registry.player;
        if (player.len != 0) {
            var code = j.empty;
            try s.registry.modules.include(a, &code, player, 0);
            const pins = try j.field(s.snapshot.value, "packages");
            for (code.object.keys()) |name| if (j.get(pins, name) == null) try trace.reads.package(name);
        }
        _ = if (player.len != 0) try graph.play(input.id, req, player) else try graph.observation(input.id, req);
        const image = if (raw.image) |*img| img else return error.ExpectedImage;
        if (image.width != input.width or image.height != input.height or !image.valid())
            return error.InvalidImageSize;
        if (cancel.load(.acquire)) return error.Cancelled;
        if (convert) |prepare| try image.prepare(prepare);
        try trace.seal();
        const ephemeral = graph.pool.ephemeral;
        s.lane.finish(&graph.pool, s.snapshot, s.snapshot.value);
        return .{ .t = input.t, .trace = trace, .image = image.retain(), .ephemeral = ephemeral };
    }
};

// Worker-private, bounded LRU. The budget is shared across all canvases.
// A cache entry owns a lease on the same immutable pixels as the viewer.
// Eviction removes its local charge. Process accounting follows the last
// user, including any observation that outlives the entire stream.
const Cache = struct {
    const global_budget = 256 * 1024 * 1024;
    var total: std.atomic.Value(usize) = .init(0);

    const Picture = struct {
        input: Input,
        frame: Frame,
        bytes: usize,
        future: bool,
    };
    entries: [planner.max_frames]Picture = undefined,
    count: usize = 0,
    stats: Stats = .{},
    history: planner.History = .{},

    fn reserve(bytes: usize) bool {
        var previous = total.load(.monotonic);
        while (previous +| bytes <= global_budget) {
            previous = total.cmpxchgWeak(previous, previous + bytes, .monotonic, .monotonic) orelse return true;
        }
        return false;
    }

    fn pop(c: *Cache, i: usize) Picture {
        const old = c.entries[i];
        c.count -= 1;
        std.mem.copyForwards(Picture, c.entries[i..c.count], c.entries[i + 1 .. c.count + 1]);
        return old;
    }
    fn drop(c: *Cache, i: usize) void {
        var old = c.pop(i);
        if (old.future) c.stats.wasted += 1;
        old.frame.deinit();
        c.stats.bytes -= old.bytes;
        _ = total.fetchSub(old.bytes, .monotonic);
    }
    fn clear(c: *Cache) void {
        while (c.count != 0) c.drop(c.count - 1);
        c.history = .{};
    }

    fn reclaim(c: *Cache, level: results.Pressure) void {
        if (level == .critical) {
            c.stats.evictions += c.count;
            return c.clear();
        }
        // Discard guesses first. A prediction already consumed has been
        // promoted to an ordinary sample, so it participates in LRU order.
        var i = c.count;
        while (i != 0) {
            i -= 1;
            if (c.entries[i].future) {
                c.stats.evictions += 1;
                c.drop(i);
            }
        }
        const cold = c.count / 2;
        for (0..cold) |_| c.drop(0);
        c.stats.evictions += cold;
    }

    // Planner units are RGBA bytes. Translate the number of slots using
    // actual cost (including a prepared CPU display surface, if any).
    fn available(c: *const Cache, config: Config, input: Input, cost: usize) Config {
        var cfg = config;
        if (!input.ordered() and !results.predictionsAllowed()) cfg.prefetch = false;
        cfg.budget = @min(cfg.budget, c.stats.bytes + (global_budget -| total.load(.monotonic)));
        const rgba = @as(usize, input.width) *| input.height *| 4;
        if (cost > rgba) cfg.budget = (cfg.budget / cost) * rgba;
        return cfg;
    }

    const Admission = struct { store: bool, protect: bool = false };

    fn admit(c: *Cache, input: Input, budget: usize, missing: bool) Admission {
        const bytes = @as(usize, input.width) *| input.height *| 4;
        const capacity = if (bytes == 0) 0 else budget / bytes;
        const protect = capacity != 0 and c.count >= capacity and
            c.history.keepResident(input, c.entries[0].input, capacity);
        const store = c.history.admit(input, budget);
        if (missing and store and protect) c.stats.cycle_kept += 1;
        return .{ .store = store and !protect, .protect = protect };
    }

    fn find(c: *Cache, a: j.A, source: *Source, input: Input) ?usize {
        for (c.entries[0..c.count], 0..) |e, i| {
            if (!e.input.sameSize(input) or e.input.t != input.t) continue;
            if (e.frame.matches(a, source.snapshot, &source.registry.modules)) return i;
            c.drop(i);
            c.stats.invalidations += 1;
            break;
        }
        return null;
    }

    fn hit(c: *Cache, i: usize, source: *Source) Frame {
        const item = &c.entries[i];
        c.stats.shared_hits += 1;
        if (item.frame.trace.snapshot != source.snapshot) c.stats.reused += 1;
        var frame = item.frame.retain();
        frame.cached = true;
        frame.forecast = item.future;
        item.future = false;
        const entry = c.pop(i);
        c.entries[c.count] = entry;
        c.count += 1;
        return frame;
    }

    fn save(c: *Cache, config: Config, input: Input, frame: Frame, future: bool) bool {
        // Never let very large dependency descriptions crowd out the work.
        const bytes = frame.image.cost();
        if (bytes == 0 or bytes > config.budget or bytes > global_budget or frame.trace.arena.queryCapacity() > 1024 * 1024) return false;
        while (c.count == c.entries.len or c.stats.bytes > config.budget - bytes) {
            c.stats.evictions += 1;
            c.drop(0);
        }
        if (!reserve(bytes)) return false;
        c.entries[c.count] = .{ .input = input, .frame = frame.retain(), .bytes = bytes, .future = future };
        c.count += 1;
        c.stats.bytes += bytes;
        c.stats.peak_bytes = @max(c.stats.peak_bytes, c.stats.bytes);
        return true;
    }
};

const Change = struct {
    snapshot: ?*Snapshot = null,
    registry: ?*renderer.Registry = null,
    input: ?Input = null, // null releases the current source
    // A live tick may coalesce with an earlier result. A scheduled tick
    // already has its exact picture and only asks to extend the sequence.
    advance: enum { demand, live, ordered } = .demand,
    submitted: u64 = 0,

    fn discard(change: Change) void {
        if (change.snapshot) |s| s.release();
        if (change.registry) |r| r.destroy();
    }
};

const Failure = struct { err: anyerror, detail: j.S };

const Worker = struct {
    io: std.Io,
    convert: Convert,
    thread: std.Thread = undefined,
    mutex: std.Io.Mutex = .init,
    notice: results.PressureNotice,
    quit: bool = false,
    generation: u64 = 0,
    abort: std.atomic.Value(bool) = .init(false),
    pending: ?Change = null,
    predicting: ?Input = null,
    ordered_prediction: bool = false,
    ready: ?Frame = null,
    due: ?Frame = null,
    awaiting: ?Frame = null,
    awaiting_tick: bool = false,
    awaiting_time: f64 = 0,
    prior_time: ?f64 = null,
    accepted: u64 = 0,
    forecasts: u64 = 0,
    scheduled_hits: u64 = 0,
    reused_offers: u64 = 0,
    discarded_forecasts: u64 = 0,
    deadlines: u64 = 0,
    feedback: planner.Feedback = .{},
    cadence: planner.Cadence = .{},
    cadence_matches: u64 = 0,
    empty_ticks: u64 = 0,
    ready_replaced: u64 = 0,
    unpresented: u64 = 0,
    held_ticks: u64 = 0,
    slow_intervals: u64 = 0,
    late_presentations: u64 = 0,
    deadline_early: u64 = 0,
    deadline_late: u64 = 0,
    deadline_inflight: u64 = 0,
    deadline_invalidated: u64 = 0,
    live_presented: u64 = 0,
    total_age_ns: u64 = 0,
    max_age_ns: u64 = 0,
    max_interval_ns: u64 = 0,
    last_display_ns: ?u64 = null,
    visible: planner.Visible = .{},
    failure: ?Failure = null,

    config: Config,
    metrics: Stats = .{},
    requests: u64 = 0,
    displayed_count: u64 = 0,
    replaced: u64 = 0,

    fn start(io: std.Io, convert: Convert, config: Config) !*Worker {
        const w = try heap.create(Worker);
        errdefer heap.destroy(w);
        w.* = .{ .io = io, .convert = convert, .config = config, .notice = .{ .io = io } };
        w.notice.register();
        errdefer w.notice.unregister();
        w.thread = try std.Thread.spawn(.{ .stack_size = 16 * 1024 * 1024 }, run, .{w});
        return w;
    }

    fn drop(w: *Worker, frame: *Frame) void {
        if (frame.forecast) w.discarded_forecasts += 1;
        frame.deinit();
    }

    fn replaceReady(w: *Worker) void {
        if (w.ready) |*frame| {
            w.drop(frame);
            w.ready_replaced += 1;
            w.feedback.miss();
            w.ready = null;
        }
    }

    fn abandon(w: *Worker) void {
        if (w.awaiting) |*frame| {
            if (w.awaiting_tick) w.unchanged(w.awaiting_time, w.prior_time);
            w.drop(frame);
            w.unpresented += 1;
            w.feedback.miss();
            w.awaiting = null;
            w.awaiting_tick = false;
        }
    }

    fn unchanged(w: *Worker, t: f64, prior: ?f64) void {
        if (prior != null) {
            w.held_ticks += 1;
            w.feedback.repeat();
        }
        w.visible.observe(t, prior);
    }

    fn clear(w: *Worker) void {
        w.generation +%= 1;
        // Async producers borrow this flag only until their join. Never
        // abort an in-flight demand just because the live clock advanced.
        w.abort.store(true, .release);
        w.replaceReady();
        w.abandon();
        if (w.due) |*frame| w.drop(frame);
        w.due = null;
        w.feedback = .{};
        w.cadence = .{};
        w.last_display_ns = null;
        if (w.failure) |failure| heap.free(failure.detail);
        w.failure = null;
    }

    // This thread is the only waiter. The event also allows pressure to
    // wake an idle canvas without acquiring any presentation locks.
    fn sleep(w: *Worker, ms: u32) void {
        w.mutex.unlock(w.io);
        defer w.mutex.lockUncancelable(w.io);
        if (ms == 0) return w.notice.wake.waitUncancelable(w.io);
        w.notice.wake.waitTimeout(w.io, .{ .duration = .{ .clock = .awake, .raw = .fromMilliseconds(ms) } }) catch {};
    }

    fn run(w: *Worker) void {
        var source: ?Source = null;
        defer if (source) |*s| s.deinit();
        var arena = std.heap.ArenaAllocator.init(heap);
        defer arena.deinit();
        var future: planner.Plan = .{};
        var cache: Cache = .{};
        defer cache.clear();
        var pace: planner.Pace = .{};
        var last_cost: usize = 0;
        while (true) {
            w.mutex.lockUncancelable(w.io);
            w.predicting = null;
            w.metrics = cache.stats;
            var prediction: ?Input = null;
            while (!w.quit) {
                // Clear first, then test both predicates. A concurrent post
                // either reaches take() or leaves the event set for sleep().
                w.notice.wake.reset();
                if (w.notice.take()) |level| {
                    if (future.cursor < future.limit and !future.anchor.ordered()) future = .{};
                    if (w.due) |*frame| if (!frame.scheduled) {
                        w.drop(frame);
                        w.due = null;
                    };
                    w.mutex.unlock(w.io);
                    cache.reclaim(level);
                    if (level == .critical) {
                        if (source) |*s| s.lane.clear();
                        _ = arena.reset(.free_all);
                    }
                    w.mutex.lockUncancelable(w.io);
                    w.metrics = cache.stats;
                    continue;
                }
                // Do not compute a second picture for the same refresh
                // while a live result is waiting for the canvas. A new
                // request or a receipt wakes us. Explicit work never
                // waits for an older outstanding result.
                if (w.pending) |pending| {
                    if (pending.advance != .live or w.awaiting == null) break;
                    w.sleep(0);
                    continue;
                }
                if (future.cursor < future.limit and future.anchor.live_clock and !future.anchor.ordered()) {
                    if (w.ready != null or w.awaiting != null) {
                        w.sleep(0);
                        continue;
                    }
                    // The receipt can arrive a full refresh later than
                    // render completion. Recheck both the interval and
                    // consumption feedback before starting the forecast.
                    if (w.feedback.cooldown != 0) {
                        future = .{};
                        cache.stats.backoffs += 1;
                    } else {
                        future = pace.plan(cache.available(w.config, future.anchor, last_cost), now(w.io), &cache.stats);
                    }
                    w.metrics = cache.stats;
                }
                if (future.cursor < future.limit and future.delay != 0) {
                    // Release the mutex while idle. A drag, edit or close
                    // always wakes us before the idle period elapses.
                    const ms = future.delay;
                    future.delay = 0;
                    w.sleep(ms);
                    continue;
                }
                prediction = future.next();
                if (prediction != null) break;
                w.sleep(0);
            }
            if (w.quit) {
                w.mutex.unlock(w.io);
                // The stop request can supersede the queued release. Report
                // the actual post-release footprint after the join either way.
                cache.clear();
                w.metrics = cache.stats;
                return;
            }
            const generation = w.generation;
            w.abort.store(false, .release);
            const speculative = prediction != null;
            const scheduled = speculative and future.anchor.ordered();
            w.predicting = prediction;
            w.ordered_prediction = scheduled;
            const change = w.pending orelse Change{ .input = prediction };
            w.pending = null;
            const backoff = !speculative and change.input != null and change.input.?.mode == .playing and
                !change.input.?.ordered() and w.config.prefetch and !w.feedback.allow();
            w.mutex.unlock(w.io);
            if (backoff) cache.stats.backoffs += 1;
            if (!speculative) future = .{};

            if (change.registry != null or change.input == null) {
                cache.clear();
                pace = .{};
                last_cost = 0;
                if (source) |*s| s.deinit();
                source = if (change.registry) |r| .{
                    .snapshot = change.snapshot.?,
                    .registry = r,
                    .cache_sources = w.config.budget != 0,
                } else null;
            } else if (change.snapshot) |next| {
                source.?.advance(next);
            }
            const input = change.input orelse {
                // A hidden tab can outlive its last playback by hours.
                _ = arena.reset(.free_all);
                continue;
            };
            if (!speculative) pace.demand(input, change.submitted);
            if (change.advance == .ordered) {
                if (input.ordered()) future = pace.plan(cache.available(w.config, input, last_cost), now(w.io), &cache.stats);
                continue;
            }
            if (change.advance == .live and !backoff) {
                future = pace.plan(cache.available(w.config, input, last_cost), now(w.io), &cache.stats);
                // A picture was just shown. If cadence became erratic
                // or the renderer got slow, start the demand pipeline now
                // so the next refresh has an exact sample to present.
                if (future.limit != 0) continue;
            }
            _ = arena.reset(.retain_capacity);
            var detail: ?j.S = null;
            const before = cache.stats;
            const found = cache.find(arena.allocator(), &source.?, input);
            if (speculative and found != null and !input.live_clock and !scheduled) continue;
            const start_ns = now(w.io);
            const result = if (found) |i| cache.hit(i, &source.?) else source.?.render(arena.allocator(), input, speculative, scheduled, w.convert, &detail, &w.abort);
            if (found == null) {
                const elapsed = now(w.io) -| start_ns;
                if (speculative) {
                    cache.stats.prefetched += 1;
                    if (scheduled) cache.stats.scheduled += 1;
                    cache.stats.prefetch_ns += elapsed;
                } else {
                    cache.stats.renders += 1;
                    cache.stats.render_ns += elapsed;
                }
                pace.measured(elapsed);
            }
            var stored = false;
            var constrained = false;
            if (result) |frame| {
                last_cost = frame.image.cost();
                const cfg = cache.available(w.config, input, last_cost);
                const admit: Cache.Admission = if (input.live_clock or speculative)
                    .{ .store = scheduled or (speculative and !input.live_clock) }
                else
                    cache.admit(input, cfg.budget, found == null);
                if (frame.ephemeral) {
                    cache.stats.transient += 1;
                    future = .{};
                } else if ((scheduled or !input.live_clock) and found == null and !w.abort.load(.acquire)) {
                    constrained = !results.retentionAllowed();
                    if (admit.store and !constrained) {
                        // The due slot, not the cache, owns the first-use
                        // receipt for a known successor. Both lease exactly
                        // the same pixels until the next demand.
                        stored = cache.save(w.config, input, frame, speculative and !scheduled);
                    } else if (w.config.budget != 0) {
                        cache.stats.bypassed_stores += 1;
                        cache.stats.bypassed_bytes +|= last_cost;
                    }
                }
                // A paused observer may linger on a loop position. Don't
                // immediately evict its protected frames for idle neighbors.
                if (!speculative and !backoff and !frame.ephemeral and (!admit.protect or input.ordered()))
                    future = pace.plan(cfg, now(w.io), &cache.stats);
            } else |_| {}

            w.mutex.lockUncancelable(w.io);
            defer {
                w.metrics = cache.stats;
                w.mutex.unlock(w.io);
            }
            w.predicting = null;
            const obsolete = w.quit or generation != w.generation or w.abort.load(.acquire);
            if (speculative and obsolete and generation == w.generation and input.mode == .playing)
                w.feedback.miss();
            if (!obsolete and !input.live_clock and input.mode == .playing) {
                if (before.wasted != cache.stats.wasted) w.feedback.miss();
            }
            if (result) |frame| {
                if (scheduled and !frame.ephemeral and !obsolete) {
                    var offer = frame;
                    offer.scheduled = true;
                    if (!frame.cached) offer.forecast = true;
                    // An exact request may have arrived during evaluation.
                    // Publish this lease directly, including when another
                    // canvas took the last cache slot in the meantime.
                    if (w.pending) |*pending| {
                        const demand = pending.input.?;
                        std.debug.assert(demand.sameSize(input));
                        if (demand.t != input.t) {
                            // The live display skipped one grid point. Keep
                            // decoder continuity, not the superseded offer.
                            if (!frame.cached) cache.stats.wasted += 1;
                            var skipped = frame;
                            skipped.deinit();
                            continue;
                        }
                        pending.advance = .ordered;
                        if (!frame.cached) cache.stats.scheduled_joined += 1;
                        w.replaceReady();
                        w.ready = offer;
                        continue;
                    }
                    // The already requested successor remains deliverable
                    // even when pressure precludes retaining an LRU copy.
                    if (stored or frame.cached or constrained) {
                        if (w.due) |*old| w.drop(old);
                        w.due = offer;
                        continue;
                    }
                }
                if (speculative and !scheduled and !frame.ephemeral and input.live_clock and !obsolete and w.pending == null) {
                    // A forecast remains private until the clock reaches it.
                    if (w.due) |*old| w.drop(old);
                    w.due = frame;
                    w.due.?.deadline = true;
                    // A manual still can already match this predicted
                    // instant. Its reuse costs no additional evaluation.
                    if (!frame.cached) w.due.?.forecast = true;
                    cache.stats.deadline_offers += 1;
                    continue;
                }
                if (obsolete or speculative) {
                    // An exact forecast may already have entered the cache.
                    // It is then counted once, on use or eviction.
                    if (speculative and !stored and !frame.cached) cache.stats.wasted += 1;
                    if (!obsolete and input.live_clock) w.feedback.miss();
                    if (obsolete) cache.stats.cancelled += 1;
                    var discarded = frame;
                    w.drop(&discarded);
                    continue;
                }
                w.replaceReady();
                w.ready = frame;
            } else |err| {
                // A later time can succeed on the same snapshot. Never
                // erase the queued request because the previous one failed.
                future = .{};
                if (speculative) cache.stats.wasted += 1;
                if (speculative or obsolete or w.pending != null) continue;
                w.clear();
                w.failure = .{ .err = err, .detail = heap.dupe(u8, detail orelse source.?.registry.modules.diagnostic) catch "" };
            }
        }
    }
};

pub const Stream = struct {
    config: Config = .{},
    worker: ?*Worker = null,
    owner: ?*anyopaque = null,
    // These fields borrow immutable metadata from the source handed off by
    // this thread. Only replacing or cancelling it permits worker teardown.
    snapshot: ?*Snapshot = null,
    player: j.S = "",
    last: ?Input = null,
    displayed: ?Frame = null,

    pub fn stats(self: *const Stream) Stats {
        const w = self.worker orelse return .{};
        w.mutex.lockUncancelable(w.io);
        defer w.mutex.unlock(w.io);
        var result = w.metrics;
        result.requests = w.requests;
        result.displayed = w.displayed_count;
        result.deadline_hits = w.deadlines;
        result.cadence_matches = w.cadence_matches;
        result.empty_ticks = w.empty_ticks;
        result.ready_replaced = w.ready_replaced;
        result.unpresented = w.unpresented;
        result.held_ticks = w.held_ticks;
        result.late_presentations = w.late_presentations;
        result.slow_intervals = w.slow_intervals;
        result.deadline_early = w.deadline_early;
        result.deadline_late = w.deadline_late;
        result.deadline_inflight = w.deadline_inflight;
        result.deadline_invalidated = w.deadline_invalidated;
        // Include a forecast abandoned on pause or seek, but leave any
        // outstanding offer unclassified until the next clock sample.
        result.wasted += w.discarded_forecasts;
        result.live_presented = w.live_presented;
        result.total_age_ns = w.total_age_ns;
        result.max_age_ns = w.max_age_ns;
        result.max_interval_ns = w.max_interval_ns;
        result.visible_ticks = w.visible.samples;
        result.blank_ticks = w.visible.blanks;
        result.total_visible_age_ns = w.visible.total_age_ns;
        result.max_visible_age_ns = w.visible.max_age_ns;
        result.hits = w.accepted;
        result.reused += w.reused_offers;
        result.prefetch_hits = w.forecasts;
        result.scheduled_hits = w.scheduled_hits;
        result.cancelled += w.replaced;
        return result;
    }

    pub fn deinit(self: *Stream) void {
        const w = self.worker orelse return;
        self.cancel();
        w.mutex.lockUncancelable(w.io);
        w.quit = true;
        w.notice.wake.set(w.io);
        w.mutex.unlock(w.io);
        w.thread.join();
        w.notice.unregister();
        if (std.c.getenv("CUTRANS_VIDEO_STATS")) |v| {
            if (j.eq(std.mem.span(v), "1")) std.debug.print("CUTRANS_VIDEO_STATS {f}\n", .{std.json.fmt(self.stats(), .{})});
        }
        heap.destroy(w);
        self.* = .{};
    }

    pub fn cancel(self: *Stream) void {
        if (self.last == null) return;
        const w = self.worker.?;
        self.last = null;
        if (self.displayed) |*old| old.deinit();
        self.displayed = null;
        self.owner = null;
        self.snapshot = null;
        self.player = "";
        w.mutex.lockUncancelable(w.io);
        const previous = w.pending;
        if (previous != null and previous.?.input != null and previous.?.advance != .ordered) w.replaced += 1;
        w.pending = .{};
        w.clear();
        w.notice.wake.set(w.io);
        w.mutex.unlock(w.io);
        if (previous) |old| old.discard();
    }

    /// Call immediately after submitting the texture (or consuming a sample).
    /// Neither a successful lookup nor a completed render proves consumption.
    pub fn presented(self: *Stream) void {
        const w = self.worker orelse return;
        w.mutex.lockUncancelable(w.io);
        defer w.mutex.unlock(w.io);
        const next = w.awaiting orelse return;
        w.awaiting = null;
        const input = self.last.?;
        if (self.displayed) |*old| old.deinit();
        self.displayed = next;
        w.displayed_count += 1;
        if (next.cached or next.deadline or next.scheduled) w.accepted += 1;
        if (next.scheduled and !next.cached and next.trace.snapshot != self.snapshot) w.reused_offers += 1;
        if (next.forecast) w.forecasts += 1;
        if (next.scheduled and !next.cached) w.scheduled_hits += 1;
        if (next.deadline) w.deadlines += 1;
        if (next.forecast and !input.live_clock) w.feedback.used();
        if (input.live_clock) {
            const stamp = now(w.io);
            const interval = stamp -| (w.last_display_ns orelse stamp);
            w.max_interval_ns = @max(w.max_interval_ns, interval);
            w.last_display_ns = stamp;
            const age = planner.Visible.age(input.t, next.t);
            const late = input.step != 0 and @abs(input.t - next.t) > @abs(input.step) * 1.5;
            if (w.feedback.presented(interval, late, next.deadline)) w.slow_intervals += 1;
            if (late) w.late_presentations += 1;
            w.live_presented += 1;
            w.total_age_ns +|= age;
            w.max_age_ns = @max(w.max_age_ns, age);
            if (w.awaiting_tick) w.visible.observe(input.t, next.t);
            w.notice.wake.set(w.io);
        }
        w.awaiting_tick = false;
    }

    /// Poll for the first exact frame before starting a video-owned clock.
    /// The stream keeps the offer pinned. No consumption receipt is emitted.
    /// Repeating update with the same input borrows it for actual use.
    pub fn prepare(self: *Stream, a: j.A, session: anytype, space: j.S, player: ?j.S, input: Input, convert: Convert) !bool {
        if (input.live_clock or input.mode != .playing) return error.ExpectedExactPlayback;
        const delivery = try self.update(a, session, space, player, input, convert) orelse return false;
        delivery.image.release();
        return true;
    }

    /// Advance a single observer's clock. An ordinary live tick supersedes
    /// only queued work. Conversion belongs to the worker for its lifetime.
    pub fn update(self: *Stream, a: j.A, session: anytype, space: j.S, player: ?j.S, input: Input, convert: Convert) !?Delivery {
        const submitted = now(session.io);
        const owner = session.spaces.get(space) orelse return error.MissingSpace;
        const snapshot = owner.store.head;
        const name = player orelse "";
        if (self.worker == null) self.worker = try Worker.start(session.io, convert, self.config);
        const w = self.worker.?;
        const changed = self.snapshot != snapshot;
        const replace = self.owner != @as(*anyopaque, @ptrCast(owner)) or !j.eq(self.player, name) or self.last.?.id != input.id or
            (self.displayed != null and !self.displayed.?.trace.bound(&owner.modules)) or
            (changed and !equal(try j.field(self.snapshot.?.value, "packages"), try j.field(snapshot.value, "packages")));
        const registry = if (replace) try renderer.Registry.create(&owner.modules, snapshot.value, name) else null;
        const reset = replace or input.discontinuity(self.last.?);
        const moved = reset or changed or self.last.?.t != input.t;
        if (self.displayed) |*old| {
            if (reset or !input.accepts(old.t) or (changed and !old.matches(a, snapshot, &owner.modules))) {
                old.deinit();
                self.displayed = null;
            }
        }
        var unused: Change = .{};
        defer unused.discard();
        w.mutex.lockUncancelable(w.io);
        defer w.mutex.unlock(w.io);
        const revision = snapshot.value.object.get("revision").?.integer;
        // NanoUI can rebuild the same scene several times before one
        // after_frame callback. Re-offer the lease without replaying work.
        if (!moved) if (w.awaiting) |candidate| {
            if (candidate.trace.bound(&owner.modules))
                return .{ .t = candidate.t, .revision = revision, .image = candidate.image.retain() };
        };
        const submit = moved or w.awaiting != null;
        w.abandon();
        if (reset or (moved and w.failure != null)) w.clear();
        if (w.failure) |f| {
            session.modules.diagnostic = try a.dupe(u8, f.detail);
            return f.err;
        }
        if (submit) {
            w.requests += 1;
            // Interrupt only speculative work. Keep an already requested
            // live sample on track through ordinary clock advances.
            if (w.predicting) |spec| {
                // A live deadline is the handoff at this tick. An unfinished
                // forecast cannot fill it and must yield to the new demand.
                // An exact sample can still consume a matching cache entry.
                if (input.live_clock and !input.ordered() and !reset and !w.abort.load(.acquire)) w.deadline_inflight += 1;
                // Aborting a nearly finished pass destroys its decoder
                // lane. When a live refresh crosses just one extra grid
                // point, retire the result without resetting the decoder.
                // Seeks, edits and larger jumps must still interrupt it.
                const adjacent = w.ordered_prediction and input.live_clock and input.ordered() and
                    input.accepts(spec.t) and @abs(input.t - spec.t) <= @abs(input.step) * 1.000001;
                if (changed or (input.live_clock and !input.ordered()) or (spec.t != input.t and !adjacent))
                    w.abort.store(true, .release);
            }
            if (w.pending != null and w.pending.?.input != null and w.pending.?.advance != .ordered) w.replaced += 1;
            if (w.pending == null) w.pending = .{};
            if (changed or replace) {
                unused.snapshot = w.pending.?.snapshot;
                w.pending.?.snapshot = snapshot.retain();
                self.snapshot = snapshot;
            }
            if (registry) |r| {
                unused.registry = w.pending.?.registry;
                w.pending.?.registry = r;
                self.owner = owner;
                self.player = r.player;
            }
            const prior = self.last;
            self.last = input;
            w.pending.?.input = input;
            w.pending.?.submitted = submitted;
            if (input.live_clock) {
                w.feedback.tick(submitted);
                const advance = if (!reset and prior != null) input.t - prior.?.t else input.step;
                w.pending.?.input.?.lead = w.cadence.observe(advance);
                if (w.cadence.matched) w.cadence_matches += 1;
            }
            w.pending.?.advance = .demand;
            if (w.due) |*next| {
                const due = if (next.scheduled) input.t == next.t else input.due(next.t);
                if (due and next.matches(a, snapshot, &owner.modules)) {
                    w.replaceReady();
                    w.ready = next.*;
                    if (next.scheduled) w.pending.?.advance = .ordered;
                } else {
                    if (due) {
                        w.deadline_invalidated += 1;
                    } else if ((next.t - input.t) * input.step > 0) {
                        w.deadline_early += 1;
                    } else w.deadline_late += 1;
                    w.feedback.miss();
                    w.drop(next);
                }
                w.due = null;
            }
            w.notice.wake.set(w.io);
        }
        defer if (submit and input.live_clock and w.awaiting == null) {
            w.unchanged(input.t, if (self.displayed) |picture| picture.t else null);
        };
        var next = w.ready orelse {
            if (submit and !reset and input.live_clock) w.empty_ticks += 1;
            return null;
        };
        w.ready = null;
        if (!input.accepts(next.t)) {
            w.drop(&next);
            w.replaced += 1;
            return null;
        }
        if (!next.matches(a, snapshot, &owner.modules)) {
            // The first frame can race an attachment installation. Refresh
            // the registry on the next tick, even if the clock is paused.
            if (!next.trace.bound(&owner.modules)) self.owner = null;
            w.drop(&next);
            return null;
        }
        w.awaiting = next;
        w.awaiting_tick = submit and input.live_clock;
        w.awaiting_time = input.t;
        w.prior_time = if (self.displayed) |picture| picture.t else null;
        // A usable previous demand, just like an on-time forecast, can
        // bridge this refresh. Let the next job be either a fresh prediction
        // OR a demand according to measured slack and real consumption.
        if (w.awaiting_tick and !input.ordered() and !next.scheduled and !next.ephemeral and w.config.prefetch)
            w.pending.?.advance = .live;
        return .{ .t = next.t, .revision = revision, .image = next.image.retain() };
    }
};

test "pressure discards private predictions but preserves scheduled input and live image leases" {
    const t = std.testing;
    const before = Cache.total.load(.monotonic);
    const snapshot = try Snapshot.blank(t.allocator);
    defer snapshot.release();
    var modules: Modules = undefined;
    const image = try (Image{ .width = 1, .height = 1, .rgba = &.{ 6, 7, 8, 255 } }).owned();
    defer image.release();
    const trace = try Trace.create(snapshot, &modules);
    defer trace.release();
    var cache: Cache = .{};
    defer cache.clear();
    var input: Input = .{ .id = 1, .t = 0, .width = 1, .height = 1, .mode = .paused };
    for (0..5) |i| {
        input.t = @floatFromInt(i);
        try t.expect(cache.save(.{}, input, .{ .t = input.t, .trace = trace, .image = image }, i >= 3));
    }
    results.systemPressure(.warning);
    defer results.systemPressure(null);
    cache.reclaim(.warning);
    try t.expectEqual(2, cache.count);
    try t.expectEqual(2, cache.stats.wasted);
    try t.expectEqual(1, cache.entries[0].frame.t);
    try t.expect(!cache.available(.{}, input, 4).prefetch);
    input.mode = .playing;
    input.next_t = 5;
    try t.expect(cache.available(.{}, input, 4).prefetch);
    cache.reclaim(.critical);
    try t.expectEqual(0, cache.count);
    try t.expectEqual(0, cache.stats.bytes);
    try t.expectEqual(before, Cache.total.load(.monotonic));
    try t.expectEqual(8, image.rgba[2]);
    results.systemPressure(null);
    input.next_t = null;
    try t.expect(cache.available(.{}, input, 4).prefetch);
}

test "pressure wakes sleeping stream without waiting for the presentation lock" {
    const t = std.testing;
    const snapshot = try Snapshot.blank(t.allocator);
    defer snapshot.release();
    var modules: Modules = undefined;
    const image = try (Image{ .width = 1, .height = 1, .rgba = &.{ 10, 20, 30, 255 } }).owned();
    defer image.release();
    const trace = try Trace.create(snapshot, &modules);
    defer trace.release();
    var stream: Stream = .{ .last = .{ .id = 1, .t = 0, .width = 1, .height = 1 } };
    const w = try Worker.start(t.io, null, .{});
    stream.worker = w;
    defer stream.deinit();
    results.systemPressure(.warning);
    defer results.systemPressure(null);
    {
        w.mutex.lockUncancelable(w.io);
        defer w.mutex.unlock(w.io);
        const frame: Frame = .{ .t = 0, .trace = trace, .image = image };
        w.ready = frame.retain();
        w.awaiting = frame.retain();
        w.due = frame.retain();
        w.due.?.forecast = true;
        _ = results.pressure(.critical);
    }
    const started = now(t.io);
    while (now(t.io) -| started < std.time.ns_per_s * 3) {
        {
            w.mutex.lockUncancelable(w.io);
            defer w.mutex.unlock(w.io);
            if (w.due == null) {
                try t.expectEqual(10, w.ready.?.image.rgba[0]);
                try t.expectEqual(20, w.awaiting.?.image.rgba[1]);
                try t.expectEqual(1, w.discarded_forecasts);
                return;
            }
        }
        try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
    }
    return error.PressureNoticeNotReceived;
}
