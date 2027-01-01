//! The DSP used by both the VST3 ABI adapter and the native host.
//! Values are in physical units. Both paths run the same sample loop, with
//! independent state per route. All storage is reserved before processing.
const std = @import("std");
pub const book = @import("catalog.zig");
const d = @import("core.zig");
const mod = @import("pitch.zig");
const storage = @import("state.zig");
const impulse = @import("impulse.zig");
const B = d.both;
const P = d.Pair;
const fp = d.fp;
const lin = d.lin;
const pi = d.pi;
const Allocator = std.mem.Allocator;
const Kind = book.Id;
const Values = book.Values;

fn freq(tempo: f64, speed: f64, grid: f64) f64 {
    if (grid == 0) return speed;
    return tempo / (60 * book.beats[d.index(grid)]);
}
pub fn smooth(x: f64, drive: f64, style: f64, bias: f64) f64 {
    const y = x * drive + bias;
    return switch (d.index(style)) {
        0 => std.math.tanh(y),
        1 => if (y > 0) std.math.tanh(y) else std.math.tanh(1.8 * y) / 1.8,
        2 => y / @sqrt(1 + y * y),
        else => @sin(std.math.clamp(y, -1.5707963267948966, 1.5707963267948966)),
    };
}
pub fn clip(x: f64, k: f64) f64 {
    const a = @abs(x);
    if (a <= 1 - k) return x;
    if (k == 0 or a >= 1 + k) return std.math.copysign(@as(f64, 1), x);
    const z = a - 1 + k;
    return std.math.copysign(a - z * z / (4 * k), x);
}
pub fn Engine(comptime id: Kind) type {
    return struct {
        const Self = @This();
        a: Allocator,
        sr: f64,
        buf: []P,
        delay: d.Ring = .{},
        delayed: d.Ring = .{},
        target: Values,
        v: Values,
        bpm: f64 = 120,
        started: bool = false,
        changes: u16 = 0,
        counter: u8 = 0,
        f: []d.Filter = &.{},
        body: storage.Body = .simple,
        feedback: P = d.zero,
        env: f64 = 0,
        period: f64 = 0,
        phase: f64 = 0,
        other: f64 = 0,
        reduction: f64 = 0,
        overs: u64 = 0,
        mono: bool = false,
        ir: ?*impulse.Work = null,
        pub fn create(a: Allocator, sr: f64, shared: ?*const impulse.Plan) !*Self {
            if (!std.math.isFinite(sr) or sr < 8000 or sr > 384000) return error.RateUnsupported;
            const s = try a.create(Self);
            errdefer a.destroy(s);
            const buf = try a.alloc(P, storage.Layout.init(id, sr).count());
            errdefer a.free(buf);
            const defaults = book.spec(id).defaults();
            s.* = .{ .a = a, .sr = sr, .v = defaults, .target = defaults, .buf = buf };
            if (id == .impulse) s.ir = try impulse.Work.create(a, sr, shared);
            s.reset();
            return s;
        }
        pub fn destroy(s: *Self) void {
            const a = s.a;
            if (id == .impulse) if (s.ir) |processor| processor.destroy(a);
            a.free(s.buf);
            a.destroy(s);
        }
        pub fn reset(s: *Self) void {
            s.* = .{ .a = s.a, .sr = s.sr, .buf = s.buf, .v = s.target, .target = s.target, .bpm = s.bpm, .ir = s.ir };
            if (id == .impulse) s.ir.?.reset();
            storage.Layout.init(id, s.sr).prepare(id, s);
        }
        /// Free running oscillators follow the work's own time, so a picture of
        /// any moment hears the same sweep as playback from the beginning.
        pub fn seek(s: *Self, frame: i64) void {
            const n = @as(f64, @floatFromInt(frame));
            const turn = struct {
                fn at(x: f64) f64 {
                    return x - @floor(x);
                }
            }.at;
            switch (id) {
                .motion, .chorus, .phaser => s.phase = turn(n * s.period),
                .doubler => {
                    const width = s.v[4] * s.sr * 0.001;
                    s.phase = turn(n * ((1 - @exp2(s.v[0] / 1200)) / width));
                    s.other = turn(n * ((1 - @exp2(s.v[1] / 1200)) / width));
                },
                .plate => for (&s.body.plate.stages, 0..) |*stage, i| {
                    const p = B(n) * @import("plate.zig").phaseDelta(i, s.v[8] / s.sr);
                    stage.phase = p - @floor(p);
                },
                else => {},
            }
        }
        pub fn smoothingSteps(s: *const Self) u16 {
            return @intFromFloat(@ceil(s.sr * (0.024 / 8.0)));
        }
        pub fn set(s: *Self, controls: *const Values, bpm: f64) void {
            if (s.updateControls(controls, bpm)) s.setup();
        }
        inline fn updateControls(s: *Self, controls: *const Values, bpm: f64) bool {
            const tempo = if (std.math.isFinite(bpm)) std.math.clamp(bpm, 10, 999) else 120;
            const fields = book.spec(id).controls;
            var touched = false;
            for (fields, 0..) |c, i| {
                const x = controls[i];
                var next = if (std.math.isFinite(x)) std.math.clamp(x, c.low, c.high) else c.initial;
                if (c.shape == .steps) next = @round(next);
                if (next != s.target[i]) {
                    s.target[i] = next;
                    if (c.shape == .steps) {
                        s.v[i] = next;
                        touched = true;
                    } else s.changes = s.smoothingSteps();
                }
            }
            if (tempo != s.bpm) {
                s.bpm = tempo;
                touched = true;
            }
            if (!s.started) {
                s.v = s.target;
                s.changes = 0;
                s.started = true;
                return true;
            }
            return touched;
        }
        fn setup(s: *Self) void {
            const sr = s.sr;
            const v = &s.v;
            switch (id) {
                .utility => s.f[0].set(.high, sr, 12, 0.707, 0),
                .contour => s.body.bands.setup(sr, v),
                .plosive => s.body.plosive.setup(sr, v),
                .prism => s.body.prism.setup(sr, v),
                .hum => s.body.hum.setup(sr, v),
                .equalizer => d.eqFilters(s.f, sr, v),
                .compressor, .dynamic, .gate, .ducker, .deess, .multiband, .punch, .rider => s.body.dynamics.setup(id, sr, v),
                .field => s.f[0].set(if (v[1] <= 10) .pass else .high, sr, v[1], 0.707, 0),
                .room => s.body.room.setup(sr, v),
                .plate => s.body.plate.setup(sr, s.bpm, v),
                .impulse => {
                    s.f[0].set(if (v[4] <= 10) .pass else .high, sr, v[4], 0.707, 0);
                    s.f[1].set(if (v[5] >= 22000) .pass else .low, sr, v[5], 0.707, 0);
                    s.period = sr * v[2] * 0.001;
                    s.other = lin(v[0]) * (if (v[1] == 0) @as(f64, 1) else s.ir.?.plan.normalization);
                },
                .echo => {
                    const beat = book.beats[d.index(v[1])];
                    s.period = sr * @min(4, if (beat == 0) v[0] * 0.001 else 60 * beat / s.bpm);
                    s.f[0].set(.high, sr, v[5], 0.65, 0);
                    s.f[1].set(.low, sr, v[6], 0.65, 0);
                },
                .drive => {
                    s.f[0].set(if (v[4] <= 10) .pass else .high, sr, v[4], 0.707, 0);
                    s.f[1].set(.shelf_h, sr, 2200, 0.707, v[3]);
                    s.f[2].set(.high, sr, 12, 0.707, 0);
                },
                .harmonics => {
                    s.f[0].set(if (v[0] == 0) .high else .low, sr, v[1], 0.707, 0);
                    s.f[1].set(.high, sr, v[1] * (if (v[0] == 0) @as(f64, 0.92) else 1.25), 0.707, 0);
                },
                .motion => s.period = freq(s.bpm, v[0], v[1]) / sr,
                .phaser, .chorus => s.period = v[0] / sr,
                .limiter, .clip, .doubler, .cleanup, .meter, .pitch, .carve, .silk, .near, .formant, .@"align", .rack => {},
            }
        }
        inline fn smoothControls(s: *Self) void {
            if (s.smoothValues()) s.setup();
        }
        inline fn smoothValues(s: *Self) bool {
            if (s.changes == 0) return false;
            const update = s.counter == 0;
            if (update) {
                s.changes -= 1;
                if (s.changes == 0) s.v = s.target else {
                    const p = d.delay(2.5, s.sr / 8);
                    for (s.v[0..book.spec(id).controls.len], 0..) |*x, i| if (x.* != s.target[i]) {
                        x.* = d.track(x.*, s.target[i], p);
                    };
                }
            }
            s.counter = (s.counter + 1) % 8;
            return update;
        }
        pub inline fn detectDuck(s: *Self, key: P) void {
            const detection = std.math.clamp((d.db(d.amp(key)) + 42) / 30, 0, 1);
            _ = d.follow(&s.env, detection, d.delay(6, s.sr), d.delay(200, s.sr));
        }
        inline fn duckGain(s: *Self, range: f64) f64 {
            s.reduction = s.env * range;
            return lin(-s.reduction);
        }
        // The return is filtered before feedback and ducking is deliberately
        // outside that loop. The block renderer can therefore reuse the return
        // while changing wet level, output trim or duck amount.
        pub inline fn echoRead(s: *Self) P {
            const l = s.delay.tap(s.period)[0];
            const r = s.delay.tap(s.period * (1 + s.v[4] * 0.01))[1];
            return s.f[1].tick(s.f[0].tick(.{ l, r }));
        }
        pub inline fn echoWrite(s: *Self, x: P, y: P) void {
            s.delay.put(x + d.mix(y, d.swap(y), s.v[3]) * B(s.v[2] * 0.01));
        }
        pub inline fn echoMix(s: *Self, x: P, y: P, output: f64) P {
            return d.mix(x, y * B(s.duckGain(s.v[7])), s.v[8]) * B(output);
        }
        inline fn advance(s: *Self) f64 {
            const now = s.phase;
            s.phase += s.period;
            if (s.phase >= 1) s.phase -= 1;
            return now;
        }
        fn wet(s: *Self, x: P, dry: P, key: P, sc: bool) P {
            const v = &s.v;
            const sr = s.sr;
            switch (id) {
                .rack => @compileError("racks are built from ct.processor references"),
                .utility => {
                    var y = x * B(lin(v[0]));
                    y = switch (d.index(v[2])) {
                        1 => d.swap(y),
                        2, 5 => d.mid(y),
                        3 => B(y[0]),
                        4 => B(y[1]),
                        6 => d.side(y),
                        7 => .{ (y[0] + y[1]) * 0.5, (y[0] - y[1]) * 0.5 },
                        8 => .{ y[0] + y[1], y[0] - y[1] },
                        else => y,
                    };
                    if (v[3] == 1 or v[3] == 3) y[0] *= -1;
                    if (v[3] == 2 or v[3] == 3) y[1] *= -1;
                    if (v[5] == 1) y = s.f[0].tick(y);
                    const distance = @abs(v[4]) * sr * 0.001;
                    const delayed = if (distance > 0) s.delay.tap(distance) else y;
                    s.delay.put(y);
                    if (v[4] < 0) y[0] += (delayed[0] - y[0]) * @min(1, distance);
                    if (v[4] > 0) y[1] += (delayed[1] - y[1]) * @min(1, distance);
                    return d.pan(y, v[1]) * B(lin(v[6]));
                },
                .hum => return s.body.hum.tick(v, x),
                .plosive => return s.body.plosive.tick(v, x, dry, &s.reduction),
                .prism => return s.body.prism.tick(v, x, dry),
                .contour => return s.body.bands.tick(sr, v, x, key, sc, &s.reduction),
                .equalizer => return d.equalize(s.f, v, x),
                .compressor, .gate, .dynamic, .ducker, .deess, .multiband, .punch, .rider => {
                    const y = s.body.dynamics.tick(id, v, x, key, sc);
                    s.reduction = s.body.dynamics.reduction;
                    return y;
                },
                .drive => {
                    const os = s.body.shape;
                    const band = s.f[0].tick(x);
                    const original = os.referenceBand(band);
                    const settings = os.parameters(.{ v[0], v[1], v[2] });
                    const gain = lin(settings[0]);
                    const style = settings[1];
                    const bias = settings[2] * 0.01;
                    const norm = @max(0.1, smooth(1, gain, style, 0));
                    const dc = smooth(0, gain, style, bias);
                    var batch = os.expand(band);
                    for (&batch) |*sample| {
                        inline for (0..2) |i| {
                            const in = sample.*[i];
                            sample.*[i] = (smooth(in, gain, style, bias) - dc) / norm - in;
                        }
                    }
                    const y = s.f[1].tick(s.f[2].tick(original + os.collapse(batch)));
                    return d.mix(dry, y, v[5]) * B(lin(v[6]));
                },
                .clip => {
                    const os = s.body.shape;
                    const input = x * B(lin(v[0]));
                    const original = os.referenceBand(input);
                    const settings = os.parameters(.{ v[1], v[2], 0 });
                    const ceiling = lin(settings[0]);
                    const knee = settings[1] * 0.01;
                    const edge = ceiling * (1 - knee);
                    var batch = os.expand(input);
                    for (&batch) |*sample| {
                        inline for (0..2) |i| {
                            const in = sample.*[i];
                            sample.*[i] = if (@abs(in) <= edge) 0 else clip(in / ceiling, knee) * ceiling - in;
                        }
                    }
                    const residual = os.collapse(batch);
                    // The ceiling belongs to the oversampled transfer, not an
                    // additional hard clip after the reconstruction filter.
                    const y = original + residual;
                    s.reduction = @max(0, d.db(d.amp(original)) - d.db(d.amp(y)));
                    return if (v[3] == 1) -residual else y;
                },
                .harmonics => {
                    const os = s.body.shape;
                    const band = s.f[0].tick(x);
                    const settings = os.parameters(.{ v[2], v[4], 0 });
                    const gain = lin(settings[0]);
                    const even = settings[1] * 0.01;
                    var batch = os.expand(band);
                    for (&batch) |*sample| {
                        inline for (0..2) |i| {
                            const in = sample.*[i];
                            const sat = std.math.tanh(in * gain);
                            sample.*[i] = (sat - in) * (1 - even) + sat * sat * even;
                        }
                    }
                    const y = s.f[1].tick(os.collapse(batch)) * B(v[3] * 0.01);
                    return (if (v[5] == 1) y else dry + y) * B(lin(v[6]));
                },
                .field => return d.stereoField(&s.f[0], v, x),
                .plate => return s.body.plate.tick(v, x, key, &s.reduction),
                .room => {
                    s.detectDuck(key);
                    const y = s.body.room.tick(x, v) * B(s.duckGain(v[7]));
                    return d.mix(x, y, v[8]) * B(lin(v[9]));
                },
                .echo => {
                    const y = s.echoRead();
                    s.echoWrite(x, y);
                    s.detectDuck(key);
                    return s.echoMix(x, y, lin(v[9]));
                },
                .chorus, .phaser => {
                    const p = s.advance();
                    const input = x + s.feedback * B(v[4] * 0.01);
                    var y = d.zero;
                    inline for (0..2) |ch| {
                        const osc = @sin(2 * pi * (p + v[3] * fp(ch) / 360));
                        if (id == .chorus) {
                            const offset = sr * 0.001 * v[1] * (1 + v[2] * 0.0095 * osc);
                            y[ch] = s.delay.tap(offset)[ch];
                        } else {
                            const k = @tan(pi * @min(0.44, v[1] * @exp2(osc * v[2] * 0.026) / sr));
                            const a = (k - 1) / (k + 1);
                            var val = input[ch];
                            for (0..(d.index(v[5]) + 1) * 2) |i| {
                                const z = val * a + s.body.phaser[i][ch];
                                s.body.phaser[i][ch] = val - z * a;
                                val = z;
                            }
                            y[ch] = val;
                        }
                    }
                    if (id == .chorus) s.delay.put(input);
                    s.feedback = y;
                    const j: usize = if (id == .chorus) 5 else 6;
                    return d.mix(x, y, v[j]) * B(lin(v[j + 1]));
                },
                .motion => {
                    const p = s.advance() + v[5] * 0.01;
                    const t = p - @floor(p);
                    const a = switch (d.index(v[4])) {
                        1 => 1 - 4 * @abs(t - 0.5),
                        2 => std.math.tanh(15 * @sin(2 * pi * t)),
                        else => @sin(2 * pi * t),
                    };
                    const z = a * v[2] * 0.01;
                    const y = if (v[3] == 0) d.pan(x, z * 100) else if (v[3] == 1) x * B(1 - 0.005 * v[2] + 0.5 * z) else x * B(@cos(z * pi * 0.5)) + P{ -x[1], x[0] } * B(@sin(z * pi * 0.5));
                    return y * B(lin(v[6]));
                },
                .doubler => {
                    const grain = v[4] * sr * 0.001;
                    const base = v[2] * sr * 0.001 + grain * 0.5 + 2;
                    const y = P{
                        mod.shift(&s.delay, &s.phase, @exp2(v[0] / 1200), base, grain)[0],
                        mod.shift(&s.delay, &s.other, @exp2(v[1] / 1200), base + v[3] * sr * 0.001, grain)[1],
                    };
                    s.delay.put(x);
                    return d.mix(x, d.mid(y) + d.side(y) * B(v[5] * 0.01), v[6]) * B(lin(v[7]));
                },
                .limiter => {
                    const limiting = s.body.ceiling.process(x, dry, v, sr, s.delayed.data.len);
                    s.reduction = -d.db(limiting.gain);
                    return if (v[4] == 1) limiting.driven - limiting.out else limiting.out;
                },
                .meter => {
                    s.body.meter.tick(x, sr, v[2], s.mono);
                    const y = switch (d.index(v[0])) {
                        1 => d.mid(x),
                        2 => d.side(x),
                        3 => B(x[0]),
                        4 => B(x[1]),
                        5 => d.swap(x),
                        else => x,
                    };
                    return y * B(lin(v[1]));
                },
                .cleanup => return s.body.clean.tick(v, sr, x, key, sc),
                .impulse => {
                    const room = s.ir.?.tick(x);
                    const delayed = if (s.period < 1) room + B(s.period) * (s.delay.read(1) - room) else s.delay.tap(s.period);
                    s.delay.put(room);
                    var y = s.f[1].tick(s.f[0].tick(delayed)) * B(s.other);
                    const mid = B((y[0] + y[1]) * 0.5);
                    y = mid + (y - mid) * B(v[3] * 0.01);
                    return d.mix(dry, y, v[6]) * B(lin(v[7]));
                },
                .@"align" => return s.body.match.tick(v, x, key, sc),
                .silk => return @import("mask.zig").process(s.body.silk, v, sr, x, dry, &s.reduction),
                .formant => return s.body.formant.tick(v, sr, x, dry, &s.reduction),
                .near => return @import("mask.zig").process(s.body.near, v, sr, x, dry, &s.reduction),
                .carve => return s.body.carve.tick(v, sr, x, dry, key, sc, &s.reduction),
                .pitch => return s.body.pitch.tick(&s.delay, sr, v, x, s.delayed.data.len),
            }
        }
        pub inline fn tick(s: *Self, signal: P, external: ?P, bypass: bool) P {
            return s.tickMixed(signal, external, if (bypass) 0 else 1);
        }
        pub fn tickMixed(s: *Self, signal: P, external: ?P, mix: f64) P {
            const x = finite(signal);
            const key = if (external) |v| finite(v) else null;
            if (!s.started) s.set(&s.target, s.bpm);
            s.smoothControls();
            const dry = if (s.delayed.data.len == 0) x else s.delayed.read(s.delayed.data.len);
            if (s.delayed.data.len != 0) s.delayed.put(x);
            const wet_signal = s.wet(x, dry, key orelse x, key != null);
            return s.finishSample(dry, wet_signal, mix);
        }
        pub inline fn finishSample(s: *Self, dry: P, wet_signal: P, mix: f64) P {
            if (mix <= 0) return dry;
            const result = if (mix >= 1) wet_signal else d.both(mix) * wet_signal + d.both(1 - mix) * dry;
            // Leave normal floats and intersample overs untouched. Limit the
            // exceptional case of several coincident +24 dB peaks plus make-up
            // to 36.12 dBFS before they can poison another instance's state.
            if (@abs(result[0]) <= 64 and @abs(result[1]) <= 64) return result;
            s.overs +|= 1;
            return std.math.clamp(finite(result), B(-64), B(64));
        }
        pub inline fn finite(v: P) P {
            return P{ if (std.math.isFinite(v[0])) v[0] else 0, if (std.math.isFinite(v[1])) v[1] else 0 };
        }
    };
}
