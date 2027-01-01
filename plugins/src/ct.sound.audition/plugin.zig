//! A few bars to hear an effect with before anything is connected to it:
//! drums, a chord and a sung line with sharp consonants. Four seconds, the
//! same at every repetition.
const std = @import("std");
const ct = @import("cutrans");
const audio = ct.audio;
const signal = @import("signal");
const d = signal.core;
const heap = signal.heap;
const V = ct.Value;
const seconds = 4;
const loop_type = "ct.sound.audition";

fn note(key: f64) f64 {
    return 440 * @exp2((key - 69) / 12);
}
fn saw(phase: f64) f64 {
    return 2 * (phase - @floor(phase)) - 1;
}

fn compose(rate: f64) ?[]f32 {
    const n = d.index(seconds * rate);
    const out = heap.alloc(f32, n * 2) catch return null;
    @memset(out, 0);
    var dice: u32 = 0x9e3779b9;
    var body: [6]d.Filter = @splat(.{});
    var hiss: [2]d.Filter = @splat(.{});
    hiss[0].set(.high, rate, 5200, 0.8, 0);
    hiss[1].set(.high, rate, 1400, 0.8, 0);
    var phases: [4]f64 = @splat(0);
    var pitch: f64 = note(62);
    const melody = [_]f64{ 62, 65, 69, 67, 65, 62, 60, 57 };
    const chords = [_][3]f64{ .{ 50, 57, 65 }, .{ 48, 55, 64 }, .{ 46, 53, 62 }, .{ 45, 52, 60 } };
    const vowels = [_][3]f64{ .{ 760, 1180, 2700 }, .{ 380, 2100, 2900 }, .{ 480, 900, 2600 }, .{ 330, 760, 2500 } };
    // The loop runs twice, so its start already carries the end of its tail.
    for (0..2 * n) |i| {
        dice = dice *% 1664525 +% 1013904223;
        const noise = @as(f64, @floatFromInt(@as(i32, @bitCast(dice)))) / 2147483648.0;
        const t = d.fp(i % n) / rate;
        const beat = t * 2;
        const step = d.index(beat);
        const into = (beat - d.fp(step)) / 2;
        var mix = d.zero;
        // Kick on every beat of two, snare between, hat on the halves.
        if (step % 2 == 0) mix += d.both(0.42 * @exp(-into * 16) * @sin(2 * d.pi * (50 * into + 5.2 * (1 - @exp(-into * 34)))));
        const crack = hiss[1].tick(d.both(noise));
        if (step % 2 == 1) mix += d.both(0.17 * @exp(-into * 24)) * crack;
        const air = hiss[0].tick(d.both(noise));
        const half = @mod(into + 0.25, 0.25);
        mix += d.both(0.07 * @exp(-half * 60)) * air * d.Pair{ 0.8, 1.1 };
        const chord = chords[step / 2];
        const swell = @exp(-@mod(t, 1.0) * 2.2);
        for (chord, 0..) |key, k| {
            phases[k] += note(key) / rate;
            const pan = d.fp(k) * 0.3 + 0.2;
            mix += d.both(0.05 * swell * saw(phases[k])) * d.Pair{ 1 - pan, pan } * d.both(1.6);
        }
        const target = note(melody[step] + 0.18 * @sin(2 * d.pi * 5.4 * t));
        pitch += (target - pitch) * (1 - @exp(-1 / (0.02 * rate)));
        phases[3] += pitch / rate;
        const shape = vowels[step % 4];
        if (i % 64 == 0) for (0..3) |k| body[k].set(.band, rate, shape[k], 7, 0);
        var voice = d.zero;
        const glottis = d.both(saw(phases[3]));
        for (0..3) |k| voice += body[k].tick(glottis) * d.both(([_]f64{ 1, 0.6, 0.35 })[k]);
        const open = std.math.clamp((into - 0.05) / 0.03, 0, 1) * std.math.clamp((0.46 - into) / 0.05, 0, 1);
        mix += voice * d.both(0.3 * open);
        if (into < 0.07 and step % 2 == 0) mix += air * d.both(0.3 * @sin(d.pi * into / 0.07));
        if (i >= n) inline for (0..2) |ch| {
            out[(i - n) * 2 + ch] = @floatCast(mix[ch]);
        };
    }
    return out;
}

const Loop = struct { rate: u32, samples: []f32 };
fn release(raw: ?*anyopaque) callconv(.c) void {
    const loop: *Loop = @ptrCast(@alignCast(raw));
    heap.free(loop.samples);
    heap.destroy(loop);
}

export fn ct_play(raw: *ct.CT, projection: V) V {
    const c = ct.Call{ .raw = raw };
    const p = audio.handle(c, projection) orelse return c.fail("需要效果器投影");
    const target = audio.window(c, c.request()) orelse return c.fail("采样请求无效");
    if (p.rate != target.rate) return c.fail("采样请求无效");
    if (p.sidechain == audio.side_required) return c.fail("这个效果器需要侧链，请接到效果链里试听");
    const rate: f64 = @floatFromInt(target.rate);
    const extended = target.expand(p.history, p.latency) orelse return c.fail("采样请求无效");
    // The loop is kept, not the answer. Any window can be cut out of it.
    var samples: []const f32 = undefined;
    var own: ?[]f32 = null;
    defer if (own) |s| heap.free(s);
    const kept = c.get(raw.state, "loop");
    find: {
        if (raw.state != null and c.kind(kept) == ct.abi.CT_RESOURCE) if (c.handle(kept, loop_type)) |found| {
            const loop: *Loop = @ptrCast(@alignCast(found));
            if (loop.rate == p.rate) {
                samples = loop.samples;
                break :find;
            }
        };
        const made = compose(rate) orelse return c.fail("无法生成试听片段");
        samples = made;
        own = made;
        if (raw.state == null) break :find;
        const loop = heap.create(Loop) catch break :find;
        loop.* = .{ .rate = p.rate, .samples = made };
        const value = c.resource(loop_type, loop, made.len * 4, release, null);
        if (value == null) {
            heap.destroy(loop);
            break :find;
        }
        own = null;
        c.put(raw.state, "loop", value);
    }
    const total: usize = extended.frames;
    const channels: u32 = if (p.channels == 0) 2 else p.channels;
    const bytes = audio.size(extended.frames, channels);
    if (bytes == 0) return c.fail("采样请求无效");
    const input = heap.alloc(f32, bytes / @sizeOf(f32)) catch return c.fail("无法分配试听输入");
    defer heap.free(input);
    const start = extended.first;
    const length: i64 = @intCast(samples.len / 2);
    var at: usize = @intCast(@mod(start, length));
    for (0..total) |i| {
        for (0..channels) |ch| input[i * channels + ch] = samples[at * 2 + ch % 2];
        at += 1;
        if (at == samples.len / 2) at = 0;
    }
    const source = audio.PCM{ .samples = input.ptr, .window = extended, .channels = channels };
    return audio.chainAudio(c, &.{.{ .processor = p }}, target, source) orelse c.fail("效果器处理失败");
}
