//! Feed-forward dynamics. All detector inputs are stereo linked. Reduction is
//! calculated in dB except for the peak ceiling, which has a hard bound.
const std = @import("std");
const d = @import("core.zig");
const book = @import("table.zig");
const B = d.both;
const P = d.Pair;
const V = book.Values;
const lin = d.lin;
const db = d.db;
const fp = d.fp;
fn monitor(dry: P, processed: P, key: P, mode: f64) P {
    return if (mode == 1) key else if (mode == 2) dry - processed else processed;
}
pub const State = struct {
    f: [8]d.Filter = @splat(.{}),
    sr: f64 = 48000,
    attack: f64 = 0,
    release: f64 = 0,
    average: f64 = 0,
    reduction: f64 = 0,
    envelope: f64 = 0,
    peak: f64 = 0,
    ref: f64 = 0,
    hold: usize = 0,
    values: [3]f64 = @splat(0),
    open: bool = false,
    recalc: usize = 0,
    pub fn setup(s: *State, id: book.Id, sr: f64, v: *const V) void {
        s.sr = sr;
        switch (id) {
            .compressor => {
                s.attack = d.delay(v[2], sr);
                s.release = d.delay(v[3], sr);
                s.average = d.delay(v[5], sr);
                s.f[0].set(if (v[6] <= 15) .pass else .high, sr, v[6], 0.707, 0);
            },
            .gate, .ducker => {
                const off: usize = if (id == .gate) 1 else 0;
                s.attack = d.delay(v[2 + off], sr);
                s.release = d.delay(v[4 + off], sr);
                s.f[0].set(if (v[5 + off] <= 15) .pass else .high, sr, v[5 + off], 0.707, 0);
                s.f[1].set(if (v[6 + off] >= 21000) .pass else .low, sr, v[6 + off], 0.707, 0);
            },
            .dynamic, .deess => {
                const a: usize = if (id == .deess) 4 else 6;
                s.attack = d.delay(v[a], sr);
                s.release = d.delay(v[a + 1], sr);
                s.f[0].set(if (id == .deess and v[6] == 1) .high else .band, sr, v[0], if (id == .deess and v[6] == 1) 0.707 else v[1], 0);
            },
            .rider => {
                s.average = d.delay(v[4], sr);
                s.attack = d.delay(v[5], sr);
                s.release = d.delay(v[6], sr);
            },
            .punch => {
                s.f[0].set(if (v[3] <= 15) .pass else .high, sr, v[3], 0.707, 0);
                s.attack = d.delay(0.3, sr);
                s.release = d.delay(7, sr);
                s.average = d.delay(v[2], sr);
            },
            .multiband => {
                s.attack = d.delay(v[11], sr);
                s.release = d.delay(v[12], sr);
                for (&s.f, 0..) |*f, i| f.set(.low, sr, v[i % 2], 0.70710678, 0);
            },
            else => unreachable,
        }
        s.recalc = 0;
    }
    inline fn update(s: *State) bool {
        const yes = s.recalc == 0;
        s.recalc = (s.recalc + 1) % 8;
        return yes;
    }
    inline fn keyPeak(s: *State, k: P) f64 {
        return d.follow(&s.peak, d.amp(k), 0, d.delay(9, s.sr));
    }
    pub const Detection = struct { key: P, level_db: f64 };
    pub inline fn detectCompressor(s: *State, v: *const V, aux: P) Detection {
        const key = s.f[0].tick(aux);
        const peak = d.amp(key);
        s.ref = d.track(s.ref, peak * peak, s.average);
        const level = if (v[5] == 0) s.keyPeak(key) else @sqrt(s.ref);
        return .{ .key = key, .level_db = db(level) };
    }
    pub inline fn compress(s: *State, v: *const V, x: P, detected: Detection) P {
        const reduction = d.ratio(detected.level_db - v[0], v[1], v[4]);
        s.reduction = d.follow(&s.envelope, reduction, s.attack, s.release);
        return s.applyCompression(v, x, detected.key);
    }
    pub inline fn applyCompression(s: *const State, v: *const V, x: P, key: P) P {
        const wet = x * B(lin(v[7] - s.reduction));
        return monitor(x, d.mix(x, wet, v[8]), key, v[9]);
    }
    pub fn tick(s: *State, id: book.Id, v: *const V, x: P, aux: P, external: bool) P {
        switch (id) {
            .compressor => return s.compress(v, x, s.detectCompressor(v, aux)),
            .gate => {
                const key = s.f[1].tick(s.f[0].tick(aux));
                const level = db(s.keyPeak(key));
                if (level >= v[0]) {
                    s.open = true;
                    s.hold = d.index(v[4] * s.sr * 0.001);
                } else if (s.hold > 0) s.hold -= 1 else if (level < v[0] - v[1]) s.open = false;
                const reduction = if (s.open) 0 else @min(-v[2], @max(0, (v[0] - level) * (v[8] - 1)));
                s.reduction = d.follow(&s.envelope, reduction, s.release, s.attack);
                return monitor(x, x * B(lin(-s.reduction)), key, v[9]);
            },
            .ducker => {
                const key = s.f[1].tick(s.f[0].tick(aux));
                const level = db(s.keyPeak(key));
                var amount = v[1] * std.math.clamp((level - v[0] + 4) / 12, 0, 1);
                if (amount >= s.ref) {
                    s.ref = amount;
                    s.hold = d.index(v[3] * s.sr * 0.001);
                } else if (s.hold > 0) {
                    s.hold -= 1;
                    amount = s.ref;
                } else s.ref = amount;
                s.reduction = d.follow(&s.envelope, amount, s.attack, s.release);
                var y = x;
                if (v[7] == 3) {
                    if (s.update()) s.f[2].set(.peak, s.sr, v[8], v[9], -s.reduction);
                    y = s.f[2].tick(x);
                } else y += d.select(x, v[7]) * B(lin(-s.reduction) - 1);
                return monitor(x, y, key, v[10]);
            },
            .dynamic, .deess => {
                const deess = id == .deess;
                const selected = if (deess) x else d.select(x, v[8]);
                const key = s.f[0].tick(if (external) aux else selected);
                const over = db(s.keyPeak(key)) - (if (deess) v[2] else v[4]);
                const reduction = @min(@abs(v[3]), d.ratio(over, if (deess) 6 else v[5], 4));
                s.reduction = d.follow(&s.envelope, reduction, s.attack, s.release);
                const gain = if (deess) -s.reduction else v[2] + std.math.copysign(s.reduction, v[3]);
                if (s.update()) s.f[1].set(if (deess and v[6] == 1) .shelf_h else .peak, s.sr, v[0], if (deess and v[6] == 1) 0.707 else v[1], gain);
                const y = if (deess and v[6] == 2) x * B(lin(gain)) else x + (s.f[1].tick(selected) - selected);
                return monitor(x, y * B(lin(if (deess) v[8] else v[10])), key, if (deess) v[7] else v[9]);
            },
            .rider => {
                const power = 0.5 * @reduce(.Add, x * x);
                s.ref = d.track(s.ref, power, s.average);
                const db_in = db(@sqrt(s.ref));
                // Below the floor, settle back to unity rather than lifting
                // pauses and room noise to the nominal level.
                const target = if (db_in < v[1]) 0 else std.math.clamp(db_in - v[0], -v[2], v[3]);
                s.reduction = d.follow(&s.envelope, target, s.attack, s.release);
                return x * B(lin(v[7] - s.reduction));
            },
            .punch => {
                const mag = d.amp(s.f[0].tick(x));
                const fast = d.follow(&s.peak, mag, s.attack, s.release);
                const slow = d.follow(&s.ref, mag, s.average, s.average);
                const edge = std.math.clamp((fast - slow) / (fast + slow + 0.0001) * 1.9, 0, 1);
                s.reduction = -(edge * v[0] + (1 - edge) * v[1]);
                return d.mix(x, x * B(lin(-s.reduction)), v[4]) * B(lin(v[5]));
            },
            .multiband => {
                // Complementary differences share the same low-passes.
                // At unity their sum nulls against the unprocessed input.
                const low = s.f[0].tick(x);
                const top = s.f[1].tick(x);
                const lo = if (external) s.f[2].tick(aux) else low;
                const hi = if (external) s.f[3].tick(aux) else top;
                const audio = [_]P{ low, top - low, x - top };
                const bands = [_]P{ lo, hi - lo, aux - hi };
                var y = d.zero;
                s.reduction = 0;
                for (0..3) |i| {
                    const k = 2 + i * 3;
                    const power = d.amp(bands[i]);
                    const env = d.follow(&s.values[i], power, s.attack, s.release);
                    const reduction = d.ratio(db(env) - v[k], v[k + 1], 4);
                    s.reduction = @max(s.reduction, reduction);
                    if (v[13] == 0 or v[13] == fp(i + 1)) y += audio[i] * B(lin(v[k + 2] - reduction));
                }
                return d.mix(x, y, v[14]) * B(lin(v[15]));
            },
            else => unreachable,
        }
    }
};
/// A detected maximum at input clock t can depend on x[t-32..t].
/// For latency L each of these samples exits between t+L-32 and t+L.
/// Hold a minimum for L and use at most L-32 samples of smoothing. This
/// protects even the earliest contributor without scanning an audio block.
pub const Ceiling = struct {
    const cap = 2048;
    const Running = struct {
        samples: [cap]f64 = @splat(1),
        sum: f64 = 0,
        fn filter(s: *Running, value: f64, time: usize, length: usize) f64 {
            const slot = time % length;
            s.sum += value - s.samples[slot];
            s.samples[slot] = value;
            return 1 + s.sum / fp(length);
        }
    };
    const Control = struct { drive: f64 = 1, roof: f64 = 1 };
    const Output = struct { gain: f64, driven: P, out: P };
    detector: @import("../loudness.zig").Detector = .{},
    drive: [cap]Control = @splat(.{}),
    first: Running = .{},
    second: Running = .{},
    queue: [cap]struct { gain: f64, time: usize } = undefined,
    start: usize = 0,
    len: usize = 0,
    counter: usize = 0,
    prev: f64 = 1,
    pub fn tick(s: *Ceiling, value: f64, latency: usize, release: f64, blend: f64) f64 {
        const t = s.counter;
        while (s.len > 0 and t > s.queue[s.start].time + latency) {
            s.len -= 1;
            s.start = (s.start + 1) % cap;
        }
        while (s.len > 0 and s.queue[(s.start + s.len - 1) % cap].gain >= value) s.len -= 1;
        s.queue[(s.start + s.len) % cap] = .{ .gain = value, .time = t };
        s.len += 1;
        const target = s.queue[s.start].gain;
        s.prev = @min(target, d.track(s.prev, target, release));
        const horizon = latency - 32;
        const smooth = horizon / 2;
        const before = s.first.filter(s.prev, t, horizon - smooth + 1);
        const after = s.second.filter(before, t, smooth + 1);
        s.counter += 1;
        return std.math.clamp(before + (after - before) * blend, 0, 1);
    }
    pub fn process(s: *Ceiling, x: P, dry: P, v: *const V, sr: f64, latency: usize) Output {
        const slot = s.counter % latency;
        const delayed = s.drive[slot];
        // Keep automation on the sample where it was requested, also in
        // delta monitoring. Measure the input relative to its own ceiling.
        const input: Control = .{ .drive = lin(v[0]), .roof = lin(v[1]) };
        s.drive[slot] = input;
        const tp = v[5] == 1;
        const peak = s.detector.predict(x * B(input.drive / input.roof), tp);
        const margin: f64 = if (tp) 0.9954054173515269 else 1; // -0.04 dB
        const goal = @min(1, margin / @max(1.0e-20, peak));
        const gain = s.tick(goal, latency, d.delay(v[2], sr), v[3] * 0.01);
        const driven = dry * B(delayed.drive);
        const output = std.math.clamp(driven * B(gain), B(-delayed.roof), B(delayed.roof));
        return .{ .gain = gain, .driven = driven, .out = output };
    }
};
test "limiter gain protects the delayed sample across subsequent louder peaks" {
    var c = Ceiling{};
    var fifo: [144]f64 = @splat(1);
    for (0..48100) |i| {
        const x = if (i % 239 == 179) @as(f64, 0.01) else if (i % 190 == 18) @as(f64, 0.17) else 1;
        const g = c.tick(x, 144, 0.991, 1);
        try std.testing.expect(g <= fifo[i % 144] + 1e-12 and g >= 0);
        fifo[i % 144] = x;
    }
}
