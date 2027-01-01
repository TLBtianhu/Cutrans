const std = @import("std");
const ct = @import("cutrans");
const audio = ct.audio;
const tau = std.math.tau;

/// Partials are multiples of the fundamental, decay rates in inverse seconds.
const Voice = struct {
    name: []const u8,
    attack: f64,
    decay: f64,
    vibrato: f64 = 0,
    fade: f64 = 0,
    sweep: bool = false,
    partial: []const f64,
    level: []const f64,

    fn signal(v: Voice, age: f64, frequency: f64, rate: f64, velocity: f64) f64 {
        var phase = tau * frequency * age;
        if (v.vibrato > 0) phase += frequency * v.vibrato / 5.35 * smooth(age / 0.23) * @sin(tau * 5.35 * age);
        const fade = @exp(-age * v.fade) * (0.38 + 0.62 * velocity);
        var wave: f64 = 0;
        for (v.partial, v.level, 0..) |ratio, level, h| {
            if (ratio * frequency >= rate * 0.485) break;
            var a = if (h == 0) 1 else fade;
            if (v.sweep and h != 0) a *= 0.7 + 0.3 * @cos(tau * 0.85 * age);
            wave += level * a * @sin(ratio * phase);
        }
        return wave;
    }
};
const bank = [_]Voice{
    .{ .name = "piano", .attack = 0.005, .decay = 1.25, .fade = 3.2, .partial = &.{ 1, 2.001, 3.004, 4.011, 5.021, 6.037 }, .level = &.{ 0.74, 0.35, 0.21, 0.14, 0.08, 0.05 } },
    .{ .name = "bell", .attack = 0.002, .decay = 0.84, .fade = 0.42, .partial = &.{ 1, 2.71, 4.11, 5.43, 6.8 }, .level = &.{ 0.66, 0.38, 0.29, 0.11, 0.07 } },
    .{ .name = "bass", .attack = 0.009, .decay = 0.44, .partial = &.{ 1, 2, 3, 4 }, .level = &.{ 0.95, 0.22, 0.09, 0.05 } },
    .{ .name = "pluck", .attack = 0.002, .decay = 4.2, .fade = 3.2, .partial = &.{ 1, 2, 3, 5, 6, 8 }, .level = &.{ 0.72, 0.32, -0.18, 0.13, 0.08, -0.05 } },
    .{ .name = "flute", .attack = 0.051, .decay = 0.08, .vibrato = 0.003, .partial = &.{ 1, 2, 3, 4 }, .level = &.{ 0.84, 0.18, 0.055, 0.03 } },
    .{ .name = "organ", .attack = 0.014, .decay = 0, .partial = &.{ 1, 1.5, 2, 3, 4, 6 }, .level = &.{ 0.51, 0.12, 0.37, 0.14, 0.22, 0.07 } },
    .{ .name = "whistle", .attack = 0.032, .decay = 0.2, .vibrato = 0.005, .partial = &.{ 1, 2, 3 }, .level = &.{ 0.91, 0.055, 0.017 } },
    .{ .name = "synth", .attack = 0.007, .decay = 0.12, .sweep = true, .partial = &.{ 1, 2, 3, 4, 5, 6, 7, 8 }, .level = &.{ 0.67, -0.33, 0.22, -0.16, 0.13, -0.11, 0.09, -0.08 } },
};

fn smooth(x: f64) f64 {
    return if (x >= 1) 1 else x * x * (3 - 2 * x);
}

fn field(c: ct.Call, row: ct.Value, name: ct.String) ?f64 {
    const value = c.get(row, name);
    return if (c.kind(value) == ct.abi.CT_NUMBER) c.scalar(value) else null;
}

export fn ct_score_voice(raw: *ct.CT, v: ct.Value, w: audio.Window) ct.Value {
    const c: ct.Call = .{ .raw = raw };
    if (!w.valid()) return c.fail("音频采样范围无效");
    const start: f64 = @floatFromInt(w.first);
    const rate: f64 = @floatFromInt(w.rate);
    const frames: f64 = @floatFromInt(w.frames);
    const source: u64 = @intFromFloat(c.number(v, "source"));
    // Only transfer the time window. trackKeys belongs to ct.multitrack.
    const notes = if (source == 0) null else blk: {
        const req = w.request(c) orelse return c.fail("无法创建谱面取样请求");
        const sheet = c.read(source, req) orelse return c.fail("无法读取谱面");
        const notes = c.get(sheet, "notes");
        if (c.kind(notes) != ct.abi.CT_ARRAY) return c.fail("谱面投影缺少音符数组");
        break :blk notes;
    };
    const pcm = c.buffer(audio.size(w.frames, 2)) orelse return c.fail("音频缓冲区分配失败");
    const p = std.mem.bytesAsSlice([2]f32, pcm.bytes);
    const channel = c.number(v, "channel");
    const name = c.text(c.get(v, "instrument")) orelse return c.fail("缺少乐器名称");
    const voice = for (bank) |instrument| {
        if (ct.equal(name, instrument.name)) break instrument;
    } else return c.fail("乐器不存在");
    const release = c.number(v, "release");
    const tuning = c.number(v, "tuning");
    const shift = c.number(v, "transpose");
    const invalid_note = "谱面投影中的通道、音高或力度越界";
    const invalid_time = "谱面投影需要按秒递增的 on 与 off";
    for (0..c.count(notes)) |i| {
        const n = c.at(notes, i);
        const ch = field(c, n, "channel") orelse return c.fail(invalid_note);
        const pitch = field(c, n, "pitch") orelse return c.fail(invalid_note);
        const level = field(c, n, "velocity") orelse return c.fail(invalid_note);
        if (!(ch >= 1 and ch <= 16 and pitch >= 0 and pitch <= 127 and level >= 1 and level <= 127)) return c.fail(invalid_note);
        if (channel != 0 and ch != channel) continue;
        const on = field(c, n, "on") orelse return c.fail(invalid_time);
        const off = field(c, n, "off") orelse return c.fail(invalid_time);
        if (!(off > on and on >= 0)) return c.fail(invalid_time);
        const end = off + release;
        if (end * rate <= start or on * rate >= start + frames) continue;
        const frequency = tuning * @exp2((pitch + shift - 69) / 12);
        const velocity = level / 127;
        const amplitude = 0.46 * velocity * @sqrt(velocity);
        const first: usize = @intFromFloat(@max(0, @floor(on * rate - start)));
        const last: usize = @intFromFloat(@min(frames, @ceil(end * rate - start)));
        // Derive every phase from the absolute sample, including after a seek.
        for (first..last) |j| {
            const time = (start + @as(f64, @floatFromInt(j))) / rate;
            if (time < on or time >= end) continue;
            const age = time - on;
            const env = smooth(age / voice.attack) * smooth((end - time) / release) * @exp(-voice.decay * age);
            p[j][0] += @floatCast(voice.signal(age, frequency, rate, velocity) * amplitude * env);
        }
    }
    const gain = c.number(v, "gain");
    const pan = c.number(v, "pan");
    const left = gain * @sqrt((1 - pan) * 0.5);
    const right = gain * @sqrt((1 + pan) * 0.5);
    for (p) |*frame| {
        const mono: f64 = frame[0];
        frame[0] = if (left != 0) @floatCast(std.math.tanh(mono * left)) else 0;
        frame[1] = if (right != 0) @floatCast(std.math.tanh(mono * right)) else 0;
    }
    return audio.value(c, pcm.value, 2, 0) orelse c.fail("无法创建音频投影");
}
