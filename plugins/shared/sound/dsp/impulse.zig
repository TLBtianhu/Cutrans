//! Non-uniform stereo convolution. The first 2048 taps use 256-sample
//! partitions. Longer reflections use 2048 and align behind a 256-sample
//! FIFO. A packed complex transform processes two real channels per hop.
//! Kernels never contain playback state. Work areas are private per listener.
const std = @import("std");
const d = @import("core.zig");
pub const wav = @import("impulse_wave.zig");
const window = @import("window.zig");
const P = d.Pair;
const A = std.mem.Allocator;
const Bin = @Vector(4, f32); // real LR, imaginary LR
const silence: Bin = @splat(0);
pub const latency = 256;
const boundary = 2048;
const Early = Stage(latency);
const Late = Stage(boundary);
const Values = @import("catalog.zig").Values;
pub const points = 80;
pub const Trace = [points]f32;

fn Stage(comptime hop: usize) type {
    const n = hop * 2;
    const Transform = window.Transform(n);
    const Spectrum = [hop + 1]Bin;
    const Block = [hop]P;
    return struct {
        const Self = @This();
        const Bank = []const Spectrum;
        taps: Bank,
        history: []Spectrum,
        index: usize = 0,
        cursor: usize = 0,
        valid: usize = 0,
        next: usize = 1,
        signal: Block = undefined,
        output: Block = @splat(d.zero),
        overlap: Block = @splat(d.zero),
        work: Transform.Samples = undefined,
        sum: Spectrum = @splat(silence),

        fn parts(frames: usize) usize {
            return (frames + hop - 1) / hop;
        }
        fn bytes(frames: usize) usize {
            return parts(frames) * @sizeOf(Spectrum);
        }
        fn split(buf: *const Transform.Samples, dest: *Spectrum) void {
            for (0..hop + 1) |i| {
                const p = buf[i];
                const q = buf[if (i > 0) n - i else 0];
                dest[i] = @floatCast(@as(@Vector(4, f64), .{ p[0] + q[0], p[1] + q[1], p[1] - q[1], q[0] - p[0] }) * @as(@Vector(4, f64), @splat(0.5)));
            }
        }
        fn prepare(a: A, pcm: []const P) !Bank {
            if (pcm.len == 0) return &.{};
            const kernels = try a.alloc(Spectrum, parts(pcm.len));
            var buf: Transform.Samples = undefined;
            for (kernels, 0..) |*kernel, i| {
                const chunk = pcm[i * hop .. @min((i + 1) * hop, pcm.len)];
                @memcpy(buf[0..chunk.len], chunk);
                @memset(buf[chunk.len..], d.zero);
                Transform.fft(&buf, false);
                split(&buf, kernel);
            }
            return kernels;
        }
        fn init(a: A, kernels: Bank) !Self {
            const history = try a.alloc(Spectrum, kernels.len);
            return .{ .taps = kernels, .history = history };
        }
        fn reset(s: *Self) void {
            s.index = 0;
            s.cursor = 0;
            s.valid = 0;
            s.next = 1;
            @memset(&s.output, d.zero);
            @memset(&s.overlap, d.zero);
            @memset(&s.sum, silence);
        }
        fn product(s: *Self, part: usize) void {
            const pos = if (s.cursor >= part) s.cursor - part else s.cursor + s.history.len - part;
            const old = &s.history[pos];
            for (old, &s.taps[part], &s.sum) |x, h, *dest| {
                const real = @shuffle(f32, h, undefined, @Vector(4, i32){ 0, 1, 0, 1 });
                const imag = Bin{ -h[2], -h[3], h[2], h[3] };
                const flip = @shuffle(f32, x, undefined, @Vector(4, i32){ 2, 3, 0, 1 });
                dest.* += x * real + flip * imag;
            }
        }
        fn advance(s: *Self) void {
            @memcpy(s.work[0..hop], &s.signal);
            @memset(s.work[hop..], d.zero);
            Transform.fft(&s.work, false);
            split(&s.work, &s.history[s.cursor]);
            s.product(0);
            for (s.sum, 0..) |packed_bin, k| {
                const z: @Vector(4, f64) = @floatCast(packed_bin);
                s.work[k] = .{ z[0] - z[3], z[2] + z[1] };
                if (k > 0 and k < hop) s.work[n - k] = .{ z[0] + z[3], z[1] - z[2] };
            }
            Transform.fft(&s.work, true);
            const scale = d.both(1.0 / d.fp(n));
            for (&s.output, &s.overlap, 0..) |*o, *tail, i| {
                o.* = s.work[i] * scale + tail.*;
                tail.* = s.work[i + hop] * scale;
            }
            @memset(&s.sum, silence);
            s.index = 0;
            s.next = 1;
            s.valid = @min(s.history.len - 1, s.valid + 1);
            s.cursor += 1;
            if (s.cursor == s.history.len) s.cursor = 0;
        }
        fn tick(s: *Self, x: P) P {
            const y = s.output[s.index];
            s.signal[s.index] = x;
            s.index += 1;
            // Products involving previous input blocks are already known.
            // Spread them over this hop rather than doing all at the boundary.
            while (s.next <= s.valid and (s.next - 1) * hop < s.index * s.valid) : (s.next += 1) s.product(s.next);
            if (s.index == hop) s.advance();
            return y;
        }
    };
}
pub const Plan = struct {
    early: Early.Bank,
    late: Late.Bank,
    taps: usize,
    rate: f64,
    normalization: f64,
    trace: Trace,
    meta: wav.Meta,
    digest: u64 = 0,

    pub fn create(a: A, data: []const u8, sr: f64) !Plan {
        if (data.len == 0) return studio(a, sr);
        const w = try wav.checkCanonical(data);
        const pcm = try wav.load(a, w, sr);
        defer a.free(pcm);
        return prepare(a, pcm, sr, w.meta);
    }
    fn prepare(a: A, pcm: []const P, sr: f64, meta: wav.Meta) !Plan {
        const first = @min(boundary, pcm.len);
        var energy = d.zero;
        var plot: Trace = @splat(0);
        for (pcm, 0..) |v, i| {
            energy += v * v;
            const k = i * points / pcm.len;
            plot[k] = @max(plot[k], @as(f32, @floatCast(d.amp(v))));
        }
        const power = (energy[0] + energy[1]) * 0.5;
        if (!(power >= 1e-20) or !std.math.isFinite(power)) return error.SilentImpulse;
        const early = try Early.prepare(a, pcm[0..first]);
        errdefer a.free(early);
        return .{ .early = early, .late = try Late.prepare(a, pcm[first..]), .taps = pcm.len, .rate = sr, .normalization = @min(1000, 1 / @sqrt(power)), .trace = plot, .meta = meta };
    }
    pub fn release(s: *const Plan, a: A) void {
        a.free(s.early);
        a.free(s.late);
    }
    pub fn cost(s: *const Plan) usize {
        return @sizeOf(Plan) + dataSize(s.taps);
    }
    fn dataSize(taps: usize) usize {
        return Early.bytes(@min(boundary, taps)) + Late.bytes(taps -| boundary);
    }
    // Original, synthetic short room for a useful empty insert. Make it
    // deterministic for a given rate in both hosts. No factory samples.
    pub fn factoryWave(a: A, sr: f64) ![]u8 {
        const pcm = try studioSignal(a, sr);
        defer a.free(pcm);
        return wav.stereo(a, pcm, sr);
    }
    fn studio(a: A, sr: f64) !Plan {
        const pcm = try studioSignal(a, sr);
        defer a.free(pcm);
        return prepare(a, pcm, sr, .{ .rate = @intFromFloat(sr), .channels = 2, .frames = @intCast(pcm.len) });
    }
    fn studioSignal(a: A, sr: f64) ![]P {
        const pcm = try a.alloc(P, studioLength(sr));
        @memset(pcm, d.zero);
        const paths = [_]struct { f64, P }{
            .{ 4.8, .{ 0.55, 0.23 } },   .{ 6.7, .{ 0.13, 0.51 } },    .{ 9.3, .{ -0.28, 0.19 } },
            .{ 15.4, .{ 0.31, -0.26 } }, .{ 21.8, .{ -0.13, -0.21 } }, .{ 26.1, .{ 0.09, 0.17 } },
        };
        for (paths) |p| pcm[d.index(@round(sr * p[0] / 1000))] += p[1];
        var seed: u32 = 0xb717_1231;
        var lp = d.zero;
        const pole = d.both(1 - @exp(-2 * std.math.pi * 6100 / sr));
        for (pcm, 0..) |*point, i| {
            const t = d.fp(i) / sr;
            if (t < 0.011) continue;
            var noise: P = undefined;
            inline for (0..2) |k| {
                seed = seed *% 1664525 +% 1013904223;
                noise[k] = d.fp(seed >> 8) / 8388608.0 - 1;
            }
            lp += (noise - lp) * pole;
            point.* += lp * d.both(0.075 * @min(1, (t - 0.011) * 140) * @exp(-30 * t) * @sqrt(48000 / sr));
        }
        for (pcm) |*p| p.* = @floatCast(@as(@Vector(2, f32), @floatCast(p.*)));
        return pcm;
    }
};
fn studioLength(sr: f64) usize {
    return d.index(@round(sr * 0.24));
}
pub fn cost(sr: f64, shared: ?*const Plan) usize {
    const data = Plan.dataSize(if (shared) |q| q.taps else studioLength(sr));
    return @sizeOf(Work) + data + if (shared == null) data else 0;
}
pub const Work = struct {
    plan: Plan,
    owned: bool,
    early: Early,
    late: Late,
    fifo: [latency]P = @splat(d.zero),
    head: usize = 0,

    pub fn create(a: A, sr: f64, shared: ?*const Plan) !*Work {
        const result = try a.create(Work);
        errdefer a.destroy(result);
        const ir = if (shared) |q| q.* else try Plan.create(a, "", sr);
        errdefer if (shared == null) ir.release(a);
        if (ir.rate != sr) return error.ImpulseRateMismatch;
        const early = try Early.init(a, ir.early);
        errdefer a.free(early.history);
        result.* = .{ .plan = ir, .owned = shared == null, .early = early, .late = try Late.init(a, ir.late) };
        return result;
    }
    pub fn destroy(s: *Work, a: A) void {
        a.free(s.early.history);
        a.free(s.late.history);
        if (s.owned) s.plan.release(a);
        a.destroy(s);
    }
    pub fn reset(s: *Work) void {
        s.early.reset();
        s.late.reset();
        @memset(&s.fifo, d.zero);
        s.head = 0;
    }
    pub fn tick(s: *Work, x: P) P {
        const early = s.early.tick(x);
        if (s.plan.late.len == 0) return early;
        const y = early + s.fifo[s.head];
        s.fifo[s.head] = s.late.tick(x);
        s.head = (s.head + 1) % latency;
        return y;
    }
};

test "unequal stereo early taps and whole late tail equal direct causal convolution" {
    const a = std.testing.allocator;
    const pcm = try a.alloc(P, 12967);
    defer a.free(pcm);
    const positions = [_]usize{ 0, 1, 97, 255, 256, 257, 1023, 1443, 2047, 2048, 2049, 3907, 4095, 4096, 8714, 12966 };
    @memset(pcm, d.zero);
    for (positions, 0..) |i, j| pcm[i] = .{ (1 + d.fp(j)) / 19, (9 - d.fp(j)) / 63 };
    const plan = try Plan.prepare(a, pcm, 48000, .{ .rate = 48000, .channels = 2, .frames = @intCast(pcm.len) });
    defer plan.release(a);
    const s = try Work.create(a, 48000, &plan);
    defer s.destroy(a);
    const input = try a.alloc(P, 17893);
    defer a.free(input);
    for (input, 0..) |*x, i| x.* = .{ @sin(d.fp(i) * 0.223) * 0.18, @cos(d.fp(i) * 1.451) * 0.53 };
    for (0..2) |_| {
        for (0..input.len + pcm.len + latency + 2500) |i| {
            const x = if (i < input.len) input[i] else d.zero;
            const y = s.tick(x);
            var z = d.zero;
            for (positions) |t| {
                if (i >= t + latency and i - t - latency < input.len) z += input[i - t - latency] * pcm[t];
            }
            if (d.amp(z - y) > 2e-6) return error.BadConvolution;
        }
        s.reset();
    }
}
test "identity response honours reported latency with no stereo crossover" {
    const a = std.testing.allocator;
    const plan = try Plan.prepare(a, &.{d.both(1)}, 48000, .{ .rate = 48000, .channels = 1, .frames = 1 });
    defer plan.release(a);
    const s = try Work.create(a, 48000, &plan);
    defer s.destroy(a);
    for (0..1257) |i| {
        const y = s.tick(if (i == 2) P{ 0.75, 0 } else d.zero);
        try std.testing.expectApproxEqAbs(if (i == 2 + latency) @as(f64, 0.75) else 0, y[0], 1e-6);
        try std.testing.expectApproxEqAbs(0.0, y[1], 1e-7);
    }
}
