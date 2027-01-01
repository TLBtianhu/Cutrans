//! Decides which exact times are worth computing after a requested picture.
//! Playback cadence belongs to the caller. Never replace a request by a
//! rounded time or a frame from another seek.
const std = @import("std");
const Mode = @import("demand.zig").Mode;

pub const Config = struct {
    prefetch: bool = true,
    depth: usize = 6,
    budget: usize = 64 * 1024 * 1024,
    idle_ms: u32 = 120,

    pub fn desktop() Config {
        var config: Config = .{};
        if (std.c.getenv("CUTRANS_VIDEO_PREFETCH")) |value| config.prefetch = !std.mem.eql(u8, std.mem.span(value), "0");
        if (std.c.getenv("CUTRANS_VIDEO_CACHE_MIB")) |value| {
            if (std.fmt.parseUnsigned(usize, std.mem.span(value), 10)) |n| {
                config.budget = @as(usize, @min(n, 256)) * 1024 * 1024;
            } else |_| {}
        }
        return config;
    }
};

pub const Stats = struct {
    requests: u64 = 0,
    renders: u64 = 0,
    prefetched: u64 = 0,
    // Subsets of prefetched and prefetch_hits. A joined request arrived
    // after its scheduled computation started but before publication.
    scheduled: u64 = 0,
    scheduled_hits: u64 = 0,
    scheduled_joined: u64 = 0,
    hits: u64 = 0,
    prefetch_hits: u64 = 0,
    reused: u64 = 0,
    invalidations: u64 = 0,
    cancelled: u64 = 0,
    evictions: u64 = 0,
    bypassed_stores: u64 = 0,
    bypassed_bytes: u64 = 0,
    shared_hits: u64 = 0,
    transient: u64 = 0,
    cadence_matches: u64 = 0,
    bytes: usize = 0,
    peak_bytes: usize = 0,
    render_ns: u64 = 0,
    prefetch_ns: u64 = 0,
    displayed: u64 = 0,
    deadline_offers: u64 = 0,
    deadline_hits: u64 = 0,
    backoffs: u64 = 0,
    // Forecasts suppressed by measured cadence/cost, not user cancellation.
    throttled: u64 = 0,
    wasted: u64 = 0,
    cycle_kept: u64 = 0,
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
    visible_ticks: u64 = 0,
    blank_ticks: u64 = 0,
    total_visible_age_ns: u64 = 0,
    max_visible_age_ns: u64 = 0,
};

// A prediction that was not ready can leave an old frame on the canvas.
// Count it once for the new clock tick, regardless of whether we swapped
// a buffer. Do not mix blank ticks with genuinely zero-latency frames.
pub const Visible = struct {
    samples: u64 = 0,
    blanks: u64 = 0,
    total_age_ns: u64 = 0,
    max_age_ns: u64 = 0,

    pub fn age(t: f64, displayed: f64) u64 {
        const ns = @abs(t - displayed) * std.time.ns_per_s;
        return if (ns < 0x1p64) @intFromFloat(ns) else std.math.maxInt(u64);
    }

    pub fn observe(self: *Visible, t: f64, displayed: ?f64) void {
        const stamp = displayed orelse {
            self.blanks += 1;
            return;
        };
        const lag = age(t, stamp);
        self.samples += 1;
        self.total_age_ns +|= lag;
        self.max_age_ns = @max(self.max_age_ns, lag);
    }
};

test "measure old pictures held while a new one is being rendered" {
    var visible: Visible = .{};
    visible.observe(0, null);
    visible.observe(0.25, 0.25);
    visible.observe(0.5, 0.25);
    visible.observe(0.75, 0.25);
    visible.observe(0.25, 0.5);
    try std.testing.expectEqual(@as(u64, 1), visible.blanks);
    try std.testing.expectEqual(@as(u64, 4), visible.samples);
    try std.testing.expectEqual(@as(u64, 1_000_000_000), visible.total_age_ns);
    try std.testing.expectEqual(@as(u64, 500_000_000), visible.max_age_ns);
}

// Prediction errors reflect the actual observer, including an irregular
// clock and time lost to other workers. Short bursts of demand-only work
// let that observer recover without disabling forecasts permanently.
pub const Feedback = struct {
    cooldown: u8 = 0,
    penalty: u8 = 0,
    // Track the consumer's wall clock independently of media time. A
    // repeated drawing pass at a single sample isn't a new refresh.
    tick_ns: ?u64 = null,
    period_ns: u64 = 0,
    held: bool = false,

    pub fn tick(self: *Feedback, stamp: u64) void {
        defer self.tick_ns = stamp;
        const period = stamp -| (self.tick_ns orelse return);
        // Layout may submit a burst of very short intervals while the
        // first drawable is warming. Do not cap subsequent real refreshes
        // to that startup speed.
        if (period != 0) self.period_ns = if (self.period_ns == 0) period else (self.period_ns * 7 + period) / 8;
    }

    // Repeated old pictures, skipped submissions and unusually long
    // gaps all signal contention. A timely forecast shouldn't erase a
    // penalty for a discarded picture at the same refresh.
    pub fn repeat(self: *Feedback) void {
        if (self.held) self.miss();
        self.held = true;
    }

    pub fn presented(self: *Feedback, interval: u64, late: bool, forecast: bool) bool {
        if (interval == 0) self.period_ns = 0;
        const stalled = self.period_ns != 0 and interval > 2 * self.period_ns;
        if (stalled or late) {
            self.miss();
        } else if (forecast and self.cooldown == 0) self.used();
        self.held = false;
        return stalled;
    }

    pub fn miss(self: *Feedback) void {
        // A single miss can be a transient scheduling interruption. Back
        // off longer if the latest probes show persistent misprediction.
        self.penalty = @min(5, self.penalty + 1);
        self.cooldown = @as(u8, 1) << @intCast(self.penalty);
    }

    pub fn used(self: *Feedback) void {
        self.penalty -|= 1;
        self.cooldown = 0;
    }

    pub fn allow(self: *Feedback) bool {
        if (self.cooldown == 0) return true;
        self.cooldown -= 1;
        return false;
    }
};

test "presentation gaps and repeated pictures limit forecasts until the display recovers" {
    var f: Feedback = .{};
    for (0..8) |i| f.tick(i * 20_000_000);
    try std.testing.expect(!f.presented(20_000_000, false, true));
    try std.testing.expect(f.allow());
    f.repeat();
    f.repeat();
    try std.testing.expect(!f.allow());
    try std.testing.expect(f.presented(65_000_000, false, true));
    for (0..4) |_| try std.testing.expect(!f.allow());
    try std.testing.expect(f.allow());
    try std.testing.expect(!f.presented(20_000_000, true, false));
    try std.testing.expect(!f.allow());
    for (0..7) |_| try std.testing.expect(!f.allow());
    try std.testing.expect(!f.presented(20_000_000, false, true));
    try std.testing.expect(f.allow());
}

test "repeated late work backs off and useful work restores confidence" {
    var f: Feedback = .{};
    for ([_]usize{ 2, 4, 8, 16, 32, 32 }) |delay| {
        f.miss();
        for (0..delay) |_| try std.testing.expect(!f.allow());
        try std.testing.expect(f.allow());
    }
    for (0..5) |_| f.used();
    f.miss();
    try std.testing.expect(!f.allow());
    try std.testing.expect(!f.allow());
    try std.testing.expect(f.allow());
}

// For every recent clock interval d the same frame can be presented
// without leading the clock or trailing it by half a refresh iff its offset
// falls in (max(d)/2, min(d)]. A pause, seek or reversal starts a new
// observation window. When there is no overlap, only use a continuation
// confirmed by repeated observations of the same recent pattern.
pub const Cadence = struct {
    const window = 8;
    // Three cycles of the longest candidate. This is a confidence test,
    // not a restriction on media or display rates.
    const history_len = 12;
    periods: [history_len]f64 = undefined,
    count: usize = 0,
    matched: bool = false,

    fn lead(min: f64, max: f64) f64 {
        const low = max * 0.5;
        // Treat equality obscured by clock subtraction noise as empty.
        if (low >= min * (1 - 1e-6)) return 0;
        return min - (min - low) * 0.25;
    }

    fn same(a: f64, b: f64) bool {
        return @abs(a - b) <= @min(a, b) * 1e-4;
    }

    // Two coincident suffixes can be a phase slip between independent
    // device and display clocks. A prediction beyond the shortest advance
    // needs a complete repeating rhythm, not just those two coincidences.
    fn continuation(samples: []const f64) f64 {
        const n = samples.len;
        if (n < history_len) return 0;
        cycle: for (2..history_len / 3 + 1) |period| {
            for (samples[period..], samples[0 .. n - period]) |a, b| {
                if (!same(a, b)) continue :cycle;
            }
            const next = samples[n - period];
            return lead(next, next);
        }
        // A drifting clock can still have one unambiguous transition:
        // after a long interval only a short one has followed. Reuse it
        // only if it cannot overshoot any recently observed advance.
        const min = std.mem.min(f64, samples);
        var high: f64 = 0;
        var matches: usize = 0;
        for (samples[0 .. n - 1], samples[1..]) |a, b| {
            if (!same(a, samples[n - 1])) continue;
            high = @max(high, b);
            matches += 1;
        }
        return if (matches >= 4) lead(min, high) else 0;
    }

    pub fn observe(self: *Cadence, step: f64) f64 {
        self.matched = false;
        if (step == 0 or !std.math.isFinite(step)) return 0;
        if (self.count == history_len) {
            std.mem.copyForwards(f64, self.periods[0 .. history_len - 1], self.periods[1..]);
            self.count -= 1;
        }
        self.periods[self.count] = @abs(step);
        self.count += 1;
        // Count actual media advances. The first display submission can
        // supply a real interval or an initial zero while the device starts.
        if (self.count < 3) return 0;
        const samples = self.periods[self.count -| window..self.count];
        var offset = lead(std.mem.min(f64, samples), std.mem.max(f64, samples));
        if (offset == 0) {
            offset = continuation(self.periods[0..self.count]);
            self.matched = offset != 0;
        }
        return std.math.copysign(offset, step);
    }
};

pub const Input = struct {
    id: i64,
    t: f64,
    width: u32,
    height: u32,
    image_only: bool = false,
    seek_serial: u64 = 0,
    mode: enum { manual, playing, paused } = .manual,
    // The live canvas presents the newest completed frame behind its
    // clock. Explicit sampling clients always require the requested t.
    live_clock: bool = false,
    /// The playback owner knows the next top-level sample. No promise is
    /// made about the direction, cadence or requests of any dependency.
    next_t: ?f64 = null,
    // Computed internally by Stream for an irregular live clock.
    lead: ?f64 = null,
    /// Media seconds between frames. Negative for reverse playback.
    step: f64 = 1.0 / 30.0,

    pub fn sameSize(next: Input, prev: Input) bool {
        return next.id == prev.id and next.width == prev.width and next.height == prev.height and
            next.image_only == prev.image_only;
    }

    pub fn ordered(self: Input) bool {
        return self.mode == .playing and self.next_t != null;
    }

    pub fn discontinuity(next: Input, prev: Input) bool {
        if (!next.sameSize(prev) or next.seek_serial != prev.seek_serial or next.mode != prev.mode or next.live_clock != prev.live_clock) return true;
        if (next.t == prev.t and next.next_t != prev.next_t) return true;
        if (next.mode == .paused) return next.t != prev.t;
        if (next.mode == .playing and next.step * prev.step < 0) return true;
        return if (next.step < 0) next.t > prev.t else next.t < prev.t;
    }

    pub fn accepts(self: Input, stamp: f64) bool {
        const mode: Mode = if (self.mode == .playing and self.live_clock) .continuous else .exact;
        return mode.accepts(self.t, stamp, self.step);
    }

    pub fn due(self: Input, stamp: f64) bool {
        if (!self.live_clock or self.mode != .playing or self.step == 0) return false;
        const lag = (self.t - stamp) / self.step;
        return lag >= 0 and lag < 0.5;
    }
};

pub const max_frames = 32;

// Know when *not* to copy a frame. Retain a short request history even
// when no pixels were admitted. Continuous scanning through a large movie
// does not justify evicting the stills at which the author made changes.
pub const History = struct {
    keys: [max_frames]Input = undefined,
    count: usize = 0,
    next: usize = 0,

    // Plain LRU evicts every frame of a cycle one slot larger than the
    // budget. A repeated exact position can instead pass through without
    // evicting another position seen in that same cycle.
    pub fn keepResident(self: *const History, input: Input, oldest: Input, capacity: usize) bool {
        if (input.live_clock or capacity >= self.count) return false;
        var in_cycle = false;
        for (0..self.count) |i| {
            const last = self.keys[(self.next + max_frames - 1 - i) % max_frames];
            if (last.t == oldest.t and last.sameSize(oldest)) in_cycle = true;
            if (last.t == input.t and last.sameSize(input)) return i >= capacity and in_cycle;
        }
        return false;
    }

    pub fn admit(self: *History, input: Input, budget: usize) bool {
        const bytes = @as(usize, input.width) *| input.height *| 4;
        if (bytes == 0 or bytes > budget) return false;
        const capacity = @min(max_frames, budget / bytes);
        var admit_frame = input.mode != .playing or capacity == max_frames;
        for (0..@min(self.count, capacity)) |i| {
            const last = self.keys[(self.next + max_frames - 1 - i) % max_frames];
            if (last.t == input.t and last.sameSize(input)) {
                admit_frame = true;
                break;
            }
        }
        self.keys[self.next] = input;
        self.next = (self.next + 1) % max_frames;
        self.count = @min(max_frames, self.count + 1);
        return admit_frame;
    }
};

// Worker-owned. Measure the actual wall-clock rhythm as well as the media
// clock. A long seek or a cold opening must not set the cost of every
// subsequent steady sample. Cache hits preserve the last real measurement.
pub const Pace = struct {
    last: ?Input = null,
    submitted: u64 = 0,
    interval: u64 = 0,
    recent: u64 = 0,
    cost: u64 = 0,
    run: u8 = 0,
    skipped: bool = false,

    pub fn demand(self: *Pace, input: Input, stamp: u64) void {
        if (self.last) |prev| {
            const dt = stamp -| self.submitted;
            const skipped = input.live_clock and input.ordered() and prev.ordered() and
                !input.discontinuity(prev) and prev.next_t.? != input.t;
            const steady = input.mode == .playing and !input.discontinuity(prev) and
                !skipped and (input.live_clock or @abs(input.t - prev.t - input.step) <= @abs(input.step) * 1e-6);
            if (steady and dt != 0) {
                self.run +|= 1;
                if (self.run >= 2) self.skipped = false;
                self.recent = dt;
                self.interval = if (self.interval == 0) dt else (self.interval * 3 + dt) / 4;
                if (self.run == 1) self.cost = 0;
            } else self.* = .{ .skipped = skipped };
        }
        self.last = input;
        self.submitted = stamp;
    }

    pub fn measured(self: *Pace, duration: u64) void {
        // Respond to a sudden slowdown immediately, recover over a few
        // samples, never let a cheap cache hit look like a fast renderer.
        self.cost = @max(duration, (self.cost + duration * 3) / 4);
    }

    pub fn plan(self: Pace, cfg: Config, now: u64, stats: *Stats) Plan {
        const input = self.last orelse return .{};
        var result = Plan.start(cfg, input, self.cost);
        if (input.mode != .playing or result.limit == 0) return result;
        if (input.ordered()) {
            // A live display can refresh slower than its sampling grid.
            // Once it skips a grid point, that successor isn't guaranteed.
            // Wait for two consecutive matches before extending it again.
            // Exact sequence owners never skip due to wall-clock delay.
            if (self.skipped) {
                stats.throttled += 1;
                return .{};
            }
            return result;
        }
        // A slow previous refresh must not buy a longer render budget
        // after the observer speeds up.
        const slack = @min(self.interval, self.recent) -| (now -| self.submitted);
        if (self.run < 2 or self.cost == 0 or self.cost > slack * 4 / 5) {
            stats.throttled += 1;
            return .{};
        }
        // Prepare at most one new neighbor after each demand. A cached
        // neighbor needs no work, and the next demand will extend the run.
        result.limit = 1;
        return result;
    }
};

pub const Plan = struct {
    anchor: Input = undefined,
    cursor: usize = 0,
    limit: usize = 0,
    delay: u32 = 0,

    pub fn start(config: Config, input: Input, cost_ns: u64) Plan {
        if (!config.prefetch or config.depth == 0 or input.mode == .manual) return .{};
        const bytes = @as(usize, input.width) *| input.height *| 4;
        if (bytes == 0 or bytes > config.budget) return .{};
        // No cost threshold for a known successor. It can be joined if the
        // deadline arrives during evaluation. The current frame already
        // belongs to the consumer and need not occupy a second cache slot.
        if (input.ordered()) {
            const t = input.next_t.?;
            if (!std.math.isFinite(t) or t == input.t) return .{};
            return .{ .anchor = input, .limit = 1 };
        }
        if (input.step == 0 or !std.math.isFinite(input.step)) return .{};
        // Exact and paused requests keep their own entry alongside any
        // neighbor. A live drawing is held by the canvas, never admitted
        // to this cache. Its single forecast needs only one free slot.
        const reserved: usize = @intFromBool(!input.live_clock);
        const capacity = @min(max_frames, config.budget / bytes) -| reserved;
        if (capacity == 0) return .{};
        var count = @min(config.depth, capacity);
        if (input.mode == .playing) {
            // A large speculative job must not keep the next clock sample
            // waiting. Leave expensive pictures for a stationary playhead.
            // A short interval can follow a long one. Use the time we
            // actually expect to have before the forecast is useful.
            const interval = if (input.live_clock and input.lead != null)
                @min(@abs(input.step), @abs(input.lead.?))
            else
                @abs(input.step);
            if (interval == 0) return .{};
            const fraction = @as(f64, @floatFromInt(cost_ns)) / (interval * 1e9);
            if (fraction > 0.8 or (input.live_clock and input.lead == 0)) return .{};
            count = @min(count, if (input.live_clock or fraction > 0.33) @as(usize, 1) else 3);
        }
        return .{
            .anchor = input,
            .delay = if (input.mode == .paused) config.idle_ms else 0,
            .limit = count,
        };
    }

    pub fn next(self: *Plan) ?Input {
        const root = self.anchor;
        while (self.cursor < self.limit) {
            self.cursor += 1;
            if (root.ordered()) {
                var next_input = root;
                next_input.t = root.next_t.?;
                next_input.next_t = null;
                return next_input;
            }
            const offset: f64 = @floatFromInt(if (root.mode == .paused) (self.cursor + 1) / 2 else self.cursor);
            const delta = if (root.mode == .paused and self.cursor % 2 == 0) -offset else offset;
            // Match time = index/rate exactly, including the last ULP. For
            // arbitrary clocks preserve the phase supplied by the observer.
            const rate = 1.0 / root.step;
            const index = @round(root.t * rate);
            const t = if (root.live_clock and root.mode == .playing)
                root.t + (root.lead orelse root.step * 0.75)
            else if (index / rate == root.t)
                (index + delta) / rate
            else
                root.t + delta * root.step;
            if (!std.math.isFinite(t) or t == root.t) continue;
            var input = root;
            input.t = t;
            return input;
        }
        return null;
    }
};

test "a known successor uses one slot, never extrapolates, and joins slow work" {
    const bytes = 3840 * 2160 * 4;
    var input: Input = .{ .id = 51, .width = 3840, .height = 2160, .mode = .playing, .t = 0.9, .next_t = 32.0 / 29.97 };
    var pace: Pace = .{};
    var stats: Stats = .{};
    pace.demand(input, 100);
    pace.measured(450_000_000);
    var plan = pace.plan(.{ .budget = bytes }, 450_000_100, &stats);
    const successor = plan.next().?;
    try std.testing.expectEqual(input.next_t.?, successor.t);
    try std.testing.expect(successor.next_t == null and plan.next() == null);
    try std.testing.expectEqual(0, stats.throttled);
    for ([_]Config{ .{ .depth = 0 }, .{ .budget = bytes - 1 }, .{ .prefetch = false } }) |cfg|
        try std.testing.expectEqual(0, pace.plan(cfg, 500_000_000, &stats).limit);
    input.live_clock = true;
    try std.testing.expectEqual(1, Plan.start(.{ .budget = bytes }, input, 450_000_000).limit);
    for ([_]f64{ input.t, -std.math.inf(f64), std.math.inf(f64), std.math.nan(f64) }) |bad| {
        input.next_t = bad;
        try std.testing.expectEqual(0, Plan.start(.{}, input, 0).limit);
    }
    input.next_t = 1.1;
    input.mode = .paused;
    plan = Plan.start(.{}, input, 0);
    try std.testing.expect(plan.delay != 0 and plan.next().?.t != input.next_t.?);
}

test "signed successors cross zero without losing or inventing an ordered request" {
    const step: f64 = 1.0 / 30.0;
    var input: Input = .{ .id = 1, .width = 16, .height = 16, .mode = .playing, .t = -2 * step, .live_clock = true };
    for ([_]f64{ -step, 0, step, 0, -step }) |t| {
        input.next_t = t;
        input.step = t - input.t;
        var plan = Plan.start(.{}, input, 0);
        try std.testing.expectEqual(1, plan.limit);
        const next = plan.next().?;
        try std.testing.expectEqual(t, next.t);
        try std.testing.expect(next.next_t == null and plan.next() == null);
        try std.testing.expect(!input.due(next.t));
        input.t = t;
        try std.testing.expect(input.due(next.t));
    }
}

test "a display skipping sampling points stops extending the ideal grid" {
    var pace: Pace = .{};
    var stats: Stats = .{};
    for ([_]u32{ 0, 2, 3, 5, 6, 7 }, 0..) |tick, i| {
        const t: f64 = @floatFromInt(tick);
        const input: Input = .{ .id = 1, .width = 3840, .height = 2160, .mode = .playing, .live_clock = true, .t = t / 30, .next_t = (t + 1) / 30 };
        pace.demand(input, i * 48_000_000);
        const plan = pace.plan(.{}, i * 48_000_000 + 36_000_000, &stats);
        try std.testing.expectEqual(i == 0 or i == 5, plan.limit == 1);
    }
}

test "one live forecast fits alongside a displayed 4K image, startup passes are not the refresh rate" {
    const input: Input = .{ .id = 1, .t = 3, .width = 3840, .height = 2160, .mode = .playing, .live_clock = true, .step = 0.055 };
    const slot = input.width * input.height * 4;
    try std.testing.expectEqual(1, Plan.start(.{ .budget = slot }, input, 24_000_000).limit);
    try std.testing.expectEqual(0, Plan.start(.{ .budget = slot - 1 }, input, 24_000_000).limit);
    var f: Feedback = .{};
    for (0..124) |i| f.tick(i * 1_000);
    try std.testing.expect(!f.presented(0, false, false));
    f.tick(55_123_000);
    try std.testing.expect(!f.presented(55_000_000, false, false));
    try std.testing.expect(f.allow());
}

test "clock cadence, backward direction, stationary neighbors and capacity" {
    var input: Input = .{ .id = 1, .t = 37.0 / 30.0, .width = 100, .height = 20, .mode = .playing };
    var plan = Plan.start(.{}, input, 1_000_000);
    try std.testing.expectEqual(@as(f64, 38.0 / 30.0), plan.next().?.t);
    try std.testing.expectEqual(@as(f64, 39.0 / 30.0), plan.next().?.t);
    input.step = -1.0 / 30.0;
    plan = Plan.start(.{}, input, 15_000_000);
    try std.testing.expectEqual(@as(f64, 36.0 / 30.0), plan.next().?.t);
    try std.testing.expect(plan.next() == null);
    plan = Plan.start(.{}, input, 60_000_000);
    try std.testing.expect(plan.next() == null);
    input.mode = .paused;
    plan = Plan.start(.{ .budget = 24000 }, input, 60_000_000);
    try std.testing.expectEqual(@as(f64, 36.0 / 30.0), plan.next().?.t);
    try std.testing.expectEqual(@as(f64, 38.0 / 30.0), plan.next().?.t);
    try std.testing.expect(plan.next() == null);
    input.t = 0;
    plan = Plan.start(.{}, input, 0);
    try std.testing.expectEqual(@as(f64, -1.0 / 30.0), plan.next().?.t);
    try std.testing.expectEqual(@as(f64, 1.0 / 30.0), plan.next().?.t);
}

test "live timing excludes future, stale, paused and exact sample requests" {
    var input: Input = .{ .id = 1, .t = 1, .width = 32, .height = 32, .step = 0.02, .mode = .playing, .live_clock = true };
    var plan = Plan.start(.{}, input, 100_000);
    const candidate = plan.next().?;
    try std.testing.expect(!input.due(candidate.t));
    input.t = 1.020;
    try std.testing.expect(input.due(candidate.t));
    try std.testing.expect(!input.due(1.00));
    input.mode = .paused;
    try std.testing.expect(!input.due(candidate.t));
    input.mode = .playing;
    input.live_clock = false;
    try std.testing.expect(!input.due(candidate.t));
}

test "quantized clocks varying in both directions and no useful prediction" {
    var input: Input = .{ .id = 1, .t = 4, .width = 100, .height = 30, .mode = .playing, .live_clock = true };
    for ([_]f64{ 1, -1 }) |direction| {
        var cadence: Cadence = .{};
        const block = direction * 512 / 48000;
        for ([_]f64{ 5, 4, 5, 4, 4, 5, 5, 4, 6, 4, 5 }) |samples| {
            input.step = samples * block;
            input.lead = cadence.observe(input.step);
            var plan = Plan.start(.{}, input, 1_000_000);
            if (cadence.count < 3) {
                try std.testing.expect(plan.next() == null);
                continue;
            }
            const future = plan.next().?;
            try std.testing.expect(!input.due(future.t));
            for ([_]f64{ 4, 5 }) |next| {
                var actual = input;
                actual.step = next * block;
                actual.t += actual.step;
                try std.testing.expect(actual.due(future.t));
            }
        }
        input.lead = cadence.observe(1 * block);
        var rejected = Plan.start(.{}, input, 1_000_000);
        try std.testing.expect(rejected.next() == null);
        for (0..Cadence.window) |_| input.lead = cadence.observe(2 * block);
        try std.testing.expect(input.lead.? * direction > 0);
    }
}

test "learn quantized repeated continuations but never trust a future picture" {
    const block: f64 = 557.0 / 48000.0;
    for ([_]f64{ 1, -1 }) |sign| {
        for ([_][]const f64{ &.{ 1, 2 }, &.{ 2, 1, 1 }, &.{ 1, 2, 1, 1 } }) |pattern| {
            var clock: Cadence = .{};
            var input: Input = .{ .id = 1, .t = 10, .width = 320, .height = 180, .mode = .playing, .live_clock = true };
            for (0..48) |tick| {
                const last = input.t;
                input.t += sign * pattern[tick % pattern.len] * block;
                input.step = input.t - last;
                input.lead = clock.observe(input.step);
                if (tick < Cadence.history_len) continue;
                try std.testing.expect(clock.matched);
                var plan = Plan.start(.{}, input, 1_000_000);
                const candidate = plan.next().?;
                var next = input;
                next.step = sign * pattern[(tick + 1) % pattern.len] * block;
                next.t += next.step;
                try std.testing.expect(!input.due(candidate.t));
                try std.testing.expect(next.due(candidate.t));
                next.t = input.t + input.step * 0.125;
                try std.testing.expect(!next.due(candidate.t));
            }
        }
    }
}

test "insufficient recent evidence keeps demand sampling" {
    var cadence: Cadence = .{};
    for ([_]f64{ 1, 2, 1, 3, 1, 1, 1, 7 }) |n| _ = cadence.observe(n);
    try std.testing.expectEqual(@as(f64, 0), cadence.observe(1));
    try std.testing.expect(!cadence.matched);
}

test "device and display clocks can drift through coincident short patterns" {
    // 48kHz audio reported only in complete blocks, displayed at 60Hz.
    // A short-lived alternation is not a locked 1,2,1,2 cadence.
    for ([_]f64{ 1, -1 }) |sign| {
        var clock: Cadence = .{};
        var previous: f64 = 0;
        var prediction: f64 = 0;
        var hits: usize = 0;
        for (1..481) |i| {
            const tick = sign * @as(f64, @floatFromInt(i * 800 / 557 * 557)) / 48000.0;
            const step = tick - previous;
            if (prediction != 0) {
                const lag = (step - prediction) / step;
                try std.testing.expect(lag >= 0 and lag < 0.5);
                hits += 1;
            }
            prediction = clock.observe(step);
            previous = tick;
        }
        try std.testing.expect(hits > 160);
    }
}

test "a scan bypasses large copies while revisiting within capacity or pausing admits them" {
    const budget = 64 * 1024 * 1024;
    var input: Input = .{ .id = 7, .t = 0, .width = 3840, .height = 2160, .mode = .playing };
    var history: History = .{};
    for (0..64) |i| {
        input.t = @floatFromInt(i);
        try std.testing.expect(!history.admit(input, budget));
    }
    input.t -= 1;
    try std.testing.expect(history.admit(input, budget));
    input.t -= 2;
    try std.testing.expect(!history.admit(input, budget));
    input.width /= 2;
    try std.testing.expect(!history.admit(input, budget));
    input.mode = .paused;
    try std.testing.expect(history.admit(input, budget));
    try std.testing.expect(!history.admit(input, 0));
}

test "repeated positions protect the resident subset, not unrelated seeks" {
    var input: Input = .{ .id = 3, .t = 0, .width = 48, .height = 32 };
    var history: History = .{};
    const budget = 3 * 48 * 32 * 4;
    for (0..7) |i| {
        input.t = @floatFromInt(i);
        try std.testing.expect(history.admit(input, budget));
    }
    const resident = input;
    input.t = 1;
    try std.testing.expect(history.keepResident(input, resident, 3));
    input.mode = .paused;
    try std.testing.expect(history.keepResident(input, resident, 3));
    input.mode = .playing;
    try std.testing.expect(history.keepResident(input, resident, 3));
    input.live_clock = true;
    try std.testing.expect(!history.keepResident(input, resident, 3));
    input.live_clock = false;
    try std.testing.expect(!history.keepResident(input, resident, 7));
    input.t = 5;
    try std.testing.expect(!history.keepResident(input, resident, 3));
    input.t = 1;
    input.id += 1;
    try std.testing.expect(!history.keepResident(input, resident, 3));
}

test "only free running clocks accept a completed earlier request, in their own direction" {
    var input: Input = .{ .id = 7, .t = 2, .width = 8, .height = 8 };
    try std.testing.expect(!input.accepts(1));
    input.mode = .playing;
    try std.testing.expect(!input.accepts(1));
    input.live_clock = true;
    try std.testing.expect(input.accepts(1));
    try std.testing.expect(!input.accepts(3));
    input.step = -0.01;
    try std.testing.expect(!input.accepts(1));
    try std.testing.expect(input.accepts(3));
    input.mode = .paused;
    try std.testing.expect(!input.accepts(3));
    try std.testing.expect(input.accepts(2));
}

test "actual submission rhythm gates speculative work even at a slow media rate" {
    const ms = std.time.ns_per_ms;
    var input: Input = .{ .id = 21, .t = 0, .width = 32, .height = 16, .mode = .playing, .step = 0.1 };
    var pace: Pace = .{};
    var stats: Stats = .{};
    pace.demand(input, 0);
    pace.measured(60 * ms);
    input.t += input.step;
    pace.demand(input, 100 * ms);
    pace.measured(2 * ms);
    try std.testing.expectEqual(0, pace.plan(.{}, 102 * ms, &stats).limit);
    input.t += input.step;
    pace.demand(input, 110 * ms);
    pace.measured(3 * ms);
    try std.testing.expectEqual(1, pace.plan(.{}, 113 * ms, &stats).limit);
    try std.testing.expectEqual(0, pace.plan(.{}, 118 * ms, &stats).limit);
    try std.testing.expectEqual(0, pace.plan(.{ .budget = 32 * 16 * 4 }, 113 * ms, &stats).limit);
    try std.testing.expectEqual(0, pace.plan(.{}, 190 * ms, &stats).limit);
    input.t = 10;
    pace.demand(input, 200 * ms);
    for (1..6) |i| {
        input.t += input.step;
        pace.demand(input, (200 + 10 * i) * ms);
        pace.measured(8 * ms);
    }
    try std.testing.expectEqual(0, pace.plan(.{}, 258 * ms, &stats).limit);
    input.t += input.step;
    pace.demand(input, 260 * ms);
    pace.measured(2 * ms);
    try std.testing.expectEqual(1, pace.plan(.{}, 262 * ms, &stats).limit);
    input.step *= -1;
    input.t += input.step;
    pace.demand(input, 270 * ms);
    try std.testing.expectEqual(0, pace.plan(.{}, 271 * ms, &stats).limit);
}
