//! Monophonic frequency, intensity and events. All time stamps are relative
//! to the input. 48 kHz mono -> 12 kHz -> CMNDF candidates
//! -> confidence-weighted path.
const std = @import("std");
const sig = @import("signals.zig");
const f = sig.f;
const d = sig.d;
const idx = sig.idx;
const A = std.mem.Allocator;
const core_rate = 12000;
const max_lag = 320;
pub const Config = struct {
    low: f32 = 64,
    high: f32 = 1200,
    step_ms: u32 = 10,
    gate_db: f32 = -54,
};

/// 4:1 polyphase equivalent FIR. One dot product per retained output, No phase delay in reported timestamps.
const taps = blk: {
    @setEvalBranchQuota(10000);
    var h: [33]f32 = undefined;
    var sum: f32 = 0;
    for (0..h.len) |i| {
        const x: f32 = f(i) - 16;
        const a = std.math.pi * x;
        h[i] = (if (i == 16) @as(f32, 0.19) else @sin(a * 0.19) / a) * (0.42 + 0.5 * @cos(a / 16) + 0.08 * @cos(a / 8));
        sum += h[i];
    }
    for (&h) |*v| v.* /= sum;
    break :blk h;
};
pub fn reduce(a: A, input: []const f32) ![]f32 {
    if (input.len < 4) return error.InvalidSignal;
    const n = input.len;
    const out = try a.alloc(f32, (n + 3) / 4);
    var dc: f32 = 0;
    for (out, 0..) |*v, i| {
        @setFloatMode(.optimized);
        const center = i * 4;
        var s: f32 = 0;
        if (center >= 16 and center + 16 < n) {
            const p = input[center - 16 ..][0..33];
            inline for (taps, 0..) |h, k| s += h * p[k];
        } else for (taps, 0..) |h, k| {
            if (center + k >= 16 and center + k < n + 16) s += h * input[center + k - 16];
        }
        dc += 0.012 * (s - dc);
        v.* = s - dc;
    }
    return out;
}
// Only the best six minima and their predecessor indices survive each hop.
// Costs live for two frames, so a long performance cannot exhaust precision.
const peak_count = 6;
const Point = struct { hz: f32, confidence: f32, prior: u8 };
const Path = struct {
    points: [peak_count]Point = undefined,
    n: u8 = 0,
    best: u8 = 0,
};
const Ratings = struct {
    cost: [peak_count]f32 = @splat(0),
    note: [peak_count]f32 = @splat(0),
    count: u8 = 0,
    stride: f32 = 1,
    fn insert(frame: *Ratings, path: *Path, prev: *const Ratings, hz: f32, err: f32, local: f32) void {
        const note = sig.midi(hz);
        var transition: f32 = 10;
        var ancestor: u8 = 0;
        if (prev.count == 0) transition = 0;
        for (0..prev.count) |i| {
            const change = @abs(prev.note[i] - note);
            // Penalize a one-frame octave error, but cap the cost so enough
            // evidence for a real interval always defeats continuity.
            const move = @min(change * 0.036, 0.19) * prev.stride;
            if (move + prev.cost[i] < transition) {
                transition = move + prev.cost[i];
                ancestor = @intCast(i);
            }
        }
        const score = local + transition;
        var slot = path.n;
        if (slot >= peak_count) {
            slot = 0;
            for (1..peak_count) |j| {
                if (frame.cost[j] > frame.cost[slot]) slot = @intCast(j);
            }
            if (score >= frame.cost[slot]) return;
        } else path.n += 1;
        path.points[slot] = .{ .hz = hz, .confidence = 1 - err, .prior = ancestor };
        frame.note[slot] = note;
        frame.cost[slot] = score;
        if (path.n == 1 or score < frame.cost[path.best]) path.best = slot;
    }
};
const Vec = @Vector(8, f32);
fn squareDiff(x: []const f32, lag: usize, n: usize) f32 {
    @setFloatMode(.optimized);
    var sum: Vec = @splat(0);
    var i: usize = 0;
    while (i < n) : (i += 8) {
        const left: Vec = x[i..][0..8].*;
        const right: Vec = x[i + lag ..][0..8].*;
        const delta = left - right;
        sum = @mulAdd(Vec, delta, delta, sum);
    }
    return @reduce(.Add, sum);
}
fn measure(x: []const f32, first: usize, last: usize, gate: f32, cfg: Config, path: *Path, prev: *Ratings) void {
    path.* = .{};
    var frame = Ratings{ .stride = prev.stride };
    defer {
        if (path.n > 0) {
            const best = frame.cost[path.best];
            for (frame.cost[0..path.n]) |*c| c.* -= best;
        }
        frame.count = path.n;
        prev.* = frame;
    }
    if (last + 1 >= x.len or last >= max_lag or first >= last or first < 2) return;
    const n = (x.len - last - 1) & ~@as(usize, 7);
    if (n < 32) return;
    var total: f32 = 0;
    for (x[(last + 1) / 2 ..][0..n]) |v| total += v * v;
    const rms = @sqrt(total / f(n));
    if (rms < gate or rms < 1.0e-7) return;
    var cost: [max_lag + 1]f32 = undefined;
    cost[0] = 1;
    var sum: f32 = 0;

    var raw: [max_lag + 1]f32 = undefined;
    var k: usize = 1;
    while (k <= last + 1) : (k += 1) {
        // Center both windows together. Changing the period must not
        // shift the reported timestamp near an onset or during a glide.
        const error_sum = squareDiff(x[(last + 1 - k) / 2 ..], k, n);
        raw[k] = error_sum;
        sum += error_sum;
        cost[k] = if (sum > 1e-17) error_sum * f(k) / sum else 1;
        if (k <= first) continue;
        const j = k - 1;
        if (cost[j] <= cost[k] and cost[j] < cost[j - 1] and cost[j] < 0.55) {
            // Interpolate the raw valley before normalizing. Sampling just
            // integer lags biases high voices towards a subharmonic.
            const l = raw[j - 1];
            const m = raw[j];
            const r = raw[j + 1];
            const a = @max(l + r - 2 * m, 1e-19);
            const frac = sig.clamp((l - r) * 0.5 / a, -0.5, 0.5);
            const interp = sig.clamp((m + 0.5 * frac * (r - l + frac * a)) * f(j) / @max(1.0e-19, sum - error_sum), 0, 1);
            if (interp >= 0.52) continue;
            const hz = core_rate / (f(j) + frac);
            if (hz < cfg.low * 0.997 or hz > cfg.high * 1.003) continue;
            // Prefer the shorter of equally good periods. An octave costs
            // 0.044 normalized error, well below a strongly voiced minimum.
            const penalty = @log2(f(j) + frac) * 0.044;
            frame.insert(path, prev, sig.clamp(hz, cfg.low, cfg.high), interp, interp + penalty);
        }
    }
}
pub fn pitch(a: A, input: []const f32, config: Config) !sig.Curve {
    if (!(config.low >= 40 and config.low < config.high and config.high <= 2400 and config.step_ms >= 2 and config.step_ms <= 80)) return error.InvalidDetectorRange;
    const mono = try reduce(a, input);
    defer a.free(mono);
    const hop: usize = config.step_ms * 12;
    const n = (mono.len + hop - 1) / hop;
    const start_lag = @max(2, idx(@floor(core_rate / config.high)));
    const last_lag: usize = @min(max_lag - 1, idx(@ceil(core_rate / config.low)));
    const scan: usize = ((@max(216, last_lag * 3 / 2) + 7) & ~@as(usize, 7)) + last_lag + 1;
    const floor = std.math.pow(f32, 10, config.gate_db / 20);
    const values = try a.alloc(f32, n);
    errdefer a.free(values);
    const weights = try a.alloc(f32, n);
    errdefer a.free(weights);
    var edge: [825]f32 = undefined;
    const path = try a.alloc(Path, n);
    defer a.free(path);
    var prev = Ratings{ .stride = sig.clamp(12.0 / f(config.step_ms), 0.45, 1.8) };
    for (path, 0..) |*node, i| {
        const center = i * hop;
        const source = if (center >= scan / 2 and center - scan / 2 + scan <= mono.len) mono[center - scan / 2 ..][0..scan] else blk: {
            const head = (scan / 2) -| center;
            const l = center -| scan / 2;
            const count = @min(scan - head, mono.len - l);
            @memset(edge[0..scan], 0);
            @memcpy(edge[head..][0..count], mono[l..][0..count]);
            break :blk edge[0..scan];
        };
        measure(source, start_lag, last_lag, floor, config, node, &prev);
    }
    // Backtrack each voiced run separately. Neither a score nor a
    // quantized note is involved in this estimate.
    var branch: ?u8 = null;
    for (0..n) |j| {
        const i = n - 1 - j;
        const node = &path[i];
        if (node.n == 0) {
            branch = null;
            values[i] = 0;
            weights[i] = 0;
        } else {
            const selected = node.points[branch orelse node.best];
            values[i] = selected.hz;
            weights[i] = selected.confidence;
            branch = selected.prior;
        }
    }
    // Reject impulse outliers. Never bridge a run of unvoiced consonants.
    if (n > 2) for (1..n - 1) |i| {
        if (values[i - 1] > 0 and values[i + 1] > 0 and @abs(sig.cents(values[i - 1], values[i + 1])) < 75 and
            (values[i] == 0 or @abs(sig.cents(values[i], values[i - 1])) > 400))
        {
            values[i] = sig.clamp(@sqrt(values[i - 1] * values[i + 1]), config.low, config.high);
            weights[i] = 0.7 * @min(weights[i - 1], weights[i + 1]);
        } else if (values[i - 1] == 0 and values[i + 1] == 0) {
            values[i] = 0;
            weights[i] = 0;
        }
    };
    return .{ .step = d(hop) / core_rate, .values = values, .weights = weights };
}
pub const Segmentation = struct {
    min_ms: f32 = 55,
    min_weight: f32 = 0.62,
    gap_ms: f32 = 23,
    transition: f32 = 0.84,
};
/// Continuous pitch is never replaced by integer note numbers. This is a
/// second, optional projection. Require a stable excursion before splitting.
pub fn notes(a: A, c: sig.Curve, opt: Segmentation) ![]sig.Event {
    if (c.step < 0.0001 or opt.min_ms < 1 or opt.min_ms > 10000 or opt.gap_ms > 2000) return error.ExpectedFrequencyCurve;
    const minimum = @max(1, idx(@round(opt.min_ms / (c.step * 1000))));
    const gap = idx(@round(opt.gap_ms / (c.step * 1000)));
    const confirm = @max(2, idx(@round(0.032 / c.step)));
    var out: std.ArrayList(sig.Event) = .empty;
    var i: usize = 0;
    while (i < c.values.len) {
        if (c.values[i] <= 1 or c.weight(i) < opt.min_weight) {
            i += 1;
            continue;
        }
        const begin = i;
        var end = i;
        var anchor = sig.midi(c.values[i]);
        var excursion: usize = 0;
        var direction: f32 = 0;
        var rests: usize = 0;
        while (i < c.values.len) : (i += 1) {
            const hz = c.values[i];
            if (hz <= 1 or c.weight(i) < opt.min_weight) {
                rests += 1;
                excursion = 0;
                if (rests > gap) break;
                continue;
            }
            rests = 0;
            const note = sig.midi(hz);
            const delta = note - anchor;
            if (@abs(delta) >= opt.transition and i > begin) {
                if (delta * direction < 0) excursion = 0;
                direction = delta;
                excursion += 1;
                if (excursion >= confirm) {
                    i = i + 1 - excursion;
                    end = i;
                    break;
                }
            } else {
                excursion = 0;
                anchor += 0.12 * delta;
            }
            end = i + 1;
        }
        if (end - begin < minimum) continue;
        // Weighted center after trimming transient edges; ignore unvoiced gaps.
        const trim = (end - begin) / 7;
        var sum: f32 = 0;
        var weight: f32 = 0;
        for (begin + trim..end - trim) |j| {
            if (c.values[j] <= 1 or c.weight(j) < opt.min_weight) continue;
            const w = c.weight(j);
            sum += sig.midi(c.values[j]) * w;
            weight += w;
        }
        if (weight <= 0) continue;
        try out.append(a, .{ .time = d(begin) * c.step, .duration = d(end - begin) * c.step, .value = sig.clamp(sum / weight, 0, 127), .strength = 0.8, .confidence = weight / f(end - begin - 2 * trim) });
    }
    return out.toOwnedSlice(a);
}
