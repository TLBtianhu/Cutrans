//! Four feed-forward, independently routed dynamic bells. All four keys
//! hear the same unmodified input. The actual EQs are in series. A later
//! detector therefore does not chase a moving boost made by an earlier one.
const std = @import("std");
const d = @import("core.zig");
const V = @import("table.zig").Values;
const P = d.Pair;

pub const Bands = [4]f32;
pub const flat: Bands = @splat(0);
pub const Model = enum(u32) { stereo, mid_side, left_right };
pub const count = 4;
pub const step = 6;
const interval = 8;
pub const State = struct {
    keys: [count]d.Filter = @splat(.{}),
    bells: [count]d.Filter = @splat(.{}),
    level: [count]f64 = @splat(0),
    motion: [count]f64 = @splat(0),
    actual: Bands = flat,
    attack: f64 = 0,
    release: f64 = 0,
    average: f64 = 0,
    trim: f64 = 1,
    clock: usize = 0,
    pub fn setup(s: *State, sr: f64, v: *const V) void {
        s.attack = d.delay(v[24], sr / interval);
        s.release = d.delay(v[25], sr / interval);
        s.average = d.delay(1.5, sr);
        s.trim = d.lin(v[29]);
        for (0..count) |i| {
            const k = step * i;
            s.keys[i].set(.band, sr, v[k], v[k + 2], 0);
            s.bells[i].set(.peak, sr, v[k], v[k + 2], v[k + 1] + s.motion[i]);
        }
    }
    pub fn tick(s: *State, sr: f64, v: *const V, input: P, key: P, sc: bool, gr: *f64) P {
        var y = input;
        var solo = d.zero;
        s.clock = (s.clock + 1) % interval;
        const audition = d.index(v[28]);
        gr.* = 0;
        for (0..count) |i| {
            const k = i * step;
            const route = v[k + 5];
            const detector = s.keys[i].tick(key);
            // A mono key (for example a kick into a stereo bus) may also
            // drive the Side band. An internal key follows the band.
            const filtered = if (sc) detector else d.select(detector, route);
            if (audition == i + 2) solo = filtered;
            const peak = d.amp(filtered);
            s.level[i] = d.track(s.level[i], peak * peak, s.average);
            if (s.clock == 0) {
                const span = v[k + 4];
                const excess = 0.5 * d.db(s.level[i]) - v[k + 3];
                const requested = std.math.copysign(@min(@abs(span), d.ratio(excess, v[26], v[27])), span);
                const a = if (@abs(requested) > @abs(s.motion[i])) s.attack else s.release;
                var next = d.track(s.motion[i], requested, a);
                if (@abs(next - requested) < 0.000001) next = requested;
                if (s.motion[i] != next) {
                    s.motion[i] = next;
                    s.bells[i].set(.peak, sr, v[k], v[k + 2], v[k + 1] + next);
                    s.actual[i] = @floatCast(next);
                }
            }
            // Process the complete L/R history, then project just its
            // difference. Switching from a side to a centre band cannot
            // inject yesterday's channel state into the new route.
            y += d.select(s.bells[i].tick(y) - y, route);
            if (@abs(s.motion[i]) > @abs(gr.*)) gr.* = -s.motion[i];
        }
        const result = y * d.both(s.trim);
        return if (audition == 0) result else if (audition == 1) input - result else solo;
    }
};

pub fn model(v: *const V) Model {
    var mode: Model = .stereo;
    for (0..count) |i| {
        const route = v[step * i + 5];
        if (route >= 3) return .left_right;
        if (route != 0) mode = .mid_side;
    }
    return mode;
}

/// Both projections use the exact complex transfer of the signal filters.
/// With mixed L/R and M/S routes the operations need not commute. A scalar
/// product of dB curves would show the wrong energy and even the wrong nulls.
pub const Graph = struct {
    live: [count]d.Filter = @splat(.{}),
    full: [count]d.Filter = @splat(.{}),
    basis: Model,
    pub fn init(sr: f64, v: *const V, delta: Bands) Graph {
        var g = Graph{ .basis = model(v) };
        for (0..count) |i| {
            const k = step * i;
            g.live[i].set(.peak, sr, v[k], v[k + 2], v[k + 1] + delta[i]);
            g.full[i].set(.peak, sr, v[k], v[k + 2], v[k + 1] + v[k + 4]);
        }
        return g;
    }
    pub fn eval(g: *const Graph, v: *const V, w: f64) P {
        if (g.basis == .stereo) {
            var a: f64 = 1;
            var b: f64 = 1;
            for (g.live, g.full) |f, full| {
                a *= f.power(w);
                b *= full.power(w);
            }
            return .{ v[29] + 0.5 * d.db(a), v[29] + 0.5 * d.db(b) };
        }
        const ms = g.basis == .mid_side;
        var real = [2]P{ if (ms) P{ 1, 1 } else P{ 1, 0 }, if (ms) P{ 1, -1 } else P{ 0, 1 } };
        var imag = [2]P{ d.zero, d.zero };
        for (g.live, 0..) |f, i| {
            const h = f.complexGain(w);
            const ch = v[step * i + 5];
            for (0..2) |k| {
                const x = d.select(real[k], ch);
                const y = d.select(imag[k], ch);
                real[k] += d.both(h[0] - 1) * x - d.both(h[1]) * y;
                imag[k] += d.both(h[0] - 1) * y + d.both(h[1]) * x;
            }
        }
        var result: P = undefined;
        inline for (0..2) |k| {
            const energy = @reduce(.Add, real[k] * real[k] + imag[k] * imag[k]);
            result[k] = v[29] + 0.5 * d.db(if (ms) energy * 0.5 else energy);
        }
        return result;
    }
};

test "matrix graph predicts measured audio even with mixed, noncommuting routes" {
    const c = @import("table.zig");
    var v = c.spec(.contour).defaults();
    const tones = [_]f64{ 250, 2000, 6000 };
    const routes = [_][4]f64{ .{ 0, 0, 0, 0 }, .{ 1, 2, 1, 0 }, .{ 3, 4, 1, 3 }, .{ 4, 2, 3, 2 } };
    for (routes) |route| {
        for (0..4) |i| {
            v[i * step + 1] = ([_]f64{ 5, 7, -8, -4 })[i];
            v[i * step + 4] = 0;
            v[i * step + 5] = route[i];
        }
        v[29] = -1.25;
        const graph = Graph.init(48000, &v, flat);
        for (tones) |hz| {
            const w = hz * 2 * d.pi / 48000;
            const curve = graph.eval(&v, w);
            const first: P = if (graph.basis == .mid_side) .{ 1, 1 } else .{ 1, 0 };
            const second: P = if (graph.basis == .mid_side) .{ 1, -1 } else .{ 0, 1 };
            inline for ([_]P{ first, second }, 0..) |channel, k| {
                var state: State = .{};
                state.setup(48000, &v);
                var input: f64 = 0;
                var output: f64 = 0;
                var gr: f64 = 0;
                for (0..9600) |i| {
                    const x = channel * d.both(@sin(d.fp(i) * w));
                    const y = state.tick(48000, &v, x, x, false, &gr);
                    if (i < 4800) continue;
                    input += @reduce(.Add, x * x);
                    output += @reduce(.Add, y * y);
                }
                try std.testing.expectApproxEqAbs(curve[k], 0.5 * d.db(output / input), 0.0001);
            }
        }
    }
}
test "centre-keyed Side cut preserves the other channel and all four detectors are independent" {
    const c = @import("table.zig");
    var v = c.spec(.contour).defaults();
    var state: State = .{};
    for (0..4) |i| {
        v[i * step] = 1000;
        v[i * step + 3] = -35;
        v[i * step + 4] = ([_]f64{ 4, -6, 3, -10 })[i];
        v[i * step + 5] = 2;
    }
    state.setup(48000, &v);
    var gr: f64 = 0;
    var before: f64 = 0;
    var after: f64 = 0;
    for (0..24000) |i| {
        const a = 0.05 * @sin(d.fp(i) * d.pi / 24);
        const x = P{ a + 0.12, 0.12 - a };
        const y = state.tick(48000, &v, x, d.both(8 * a), true, &gr);
        try std.testing.expectApproxEqAbs(@as(f64, 0.12), d.mid(y)[0], 1e-9);
        if (i >= 19200) {
            before += a * a;
            after += d.side(y)[0] * d.side(y)[0];
        }
    }
    try std.testing.expectApproxEqAbs(@as(f64, -9), 0.5 * d.db(after / before), 0.001);
    try std.testing.expectEqual(Bands{ 4, -6, 3, -10 }, state.actual);
    try std.testing.expectApproxEqAbs(@as(f64, 10), gr, 0.0001);
}
