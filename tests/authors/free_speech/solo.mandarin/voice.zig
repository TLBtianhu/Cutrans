// Deterministic Mandarin source-filter synthesizer. All times are milliseconds.
const std = @import("std");
pub const rate = 24000;

const Onset = enum { open, m, n, l, b, p, t, d, h, x, pause };
const Rime = enum { a, i, u, e, ai, ei, ao, wo, ua, iao, iou, an, ian };
const Syllable = struct { onset: Onset, rime: Rime, tone: u8 };
const Entry = struct { []const u8, Onset, Rime, u8 };
const lexicon = [_]Entry{
    .{ "我", .open, .wo, 3 },
    .{ "你", .n, .i, 3 },
    .{ "好", .h, .ao, 3 },
    .{ "他", .t, .a, 1 },
    .{ "她", .t, .a, 1 },
    .{ "它", .t, .a, 1 },
    .{ "妈", .m, .a, 1 },
    .{ "爸", .b, .a, 4 },
    .{ "爱", .open, .ai, 4 },
    .{ "吗", .m, .a, 0 },
    .{ "呢", .n, .e, 0 },
    .{ "了", .l, .e, 0 },
    .{ "来", .l, .ai, 2 },
    .{ "不", .b, .u, 4 },
    .{ "怕", .p, .a, 4 },
    .{ "大", .d, .a, 4 },
    .{ "小", .x, .iao, 3 },
    .{ "老", .l, .ao, 3 },
    .{ "猫", .m, .ao, 1 },
    .{ "马", .m, .a, 3 },
    .{ "毛", .m, .ao, 2 },
    .{ "米", .m, .i, 3 },
    .{ "面", .m, .ian, 4 },
    .{ "包", .b, .ao, 1 },
    .{ "宝", .b, .ao, 3 },
    .{ "跑", .p, .ao, 3 },
    .{ "花", .h, .ua, 1 },
    .{ "白", .b, .ai, 2 },
    .{ "黑", .h, .ei, 1 },
    .{ "美", .m, .ei, 3 },
    .{ "太", .t, .ai, 4 },
    .{ "天", .t, .ian, 1 },
    .{ "蓝", .l, .an, 2 },
    .{ "有", .open, .iou, 3 },
    .{ "弟", .d, .i, 4 },
    .{ "妹", .m, .ei, 4 },
    .{ "笑", .x, .iao, 4 },
    .{ "西", .x, .i, 1 },
    .{ "安", .open, .an, 1 },
};

fn read(text: *[]const u8) ?Syllable {
    for (lexicon) |entry| {
        if (!std.mem.startsWith(u8, text.*, entry[0])) continue;
        text.* = text.*[entry[0].len..];
        return .{ .onset = entry[1], .rime = entry[2], .tone = entry[3] };
    }
    for ([_][]const u8{ " ", "\n", "\t", "\r", ",", "，", "、", ".", "!", "?", "。", "！", "？" }, 0..) |stop, i| {
        if (!std.mem.startsWith(u8, text.*, stop)) continue;
        text.* = text.*[stop.len..];
        return .{ .onset = .pause, .rime = .a, .tone = if (i < 4) 0 else if (i < 7) 1 else 2 };
    }
    return null;
}

pub const Line = struct {
    units: [1000]Unit = undefined,
    len: usize = 0,
    frames: usize = 0,

    pub fn parse(line: *Line, text: []const u8, quick: bool) !void {
        var input = text;
        var spoken = false;
        while (input.len > 0) {
            if (line.len == line.units.len) return error.TooLong;
            const syllable = read(&input) orelse return error.Unknown;
            if (syllable.onset != .pause) spoken = true;
            line.units[line.len] = .{ .s = syllable };
            line.len += 1;
        }
        if (!spoken) return error.Empty;
        for (line.units[0..line.len], 0..) |*unit, idx| {
            const s = &unit.s;
            const next = if (idx + 1 < line.len) line.units[idx + 1].s else null;
            // Third-tone sandhi, 不 before a falling tone, and reduplicated kinship terms.
            if (next) |following| {
                if (s.tone == 3 and following.tone == 3) s.tone = 2;
                if (s.onset == .b and s.rime == .u and following.tone == 4) s.tone = 2;
            }
            if (idx > 0 and s.onset != .pause) {
                const prev = line.units[idx - 1].s;
                const kin = (s.onset == .m and (s.rime == .a or s.rime == .ei)) or
                    (s.onset == .b and (s.rime == .a or s.rime == .ao)) or (s.onset == .d and s.rime == .i);
                if (kin and s.onset == prev.onset and s.rime == prev.rime and s.tone == prev.tone) s.tone = 0;
            }
            const tail: usize = if (next == null or next.?.onset == .pause) 45 else 0;
            const ms: usize = if (s.onset == .pause) ([_]usize{ 65, 160, 270 })[s.tone] else ([_]usize{ 188, 296, 313, 347, 271 })[s.tone] + tail;
            unit.frames = (ms * (rate / 1000) * @as(usize, if (quick) 78 else 100)) / 100;
            line.frames += unit.frames;
        }
    }
};

fn ease(t: f64) f64 {
    const clamped = @max(0, @min(1, t));
    return clamped * clamped * (3 - 2 * clamped);
}

fn lerp(x: f64, y: f64, t: f64) f64 {
    return x + (y - x) * ease(t);
}

// Four parallel resonances. Centre frequencies in Hz and relative excitation.
const Mouth = struct {
    hz: [4]f64,
    gain: [4]f64,

    fn to(start: Mouth, b: Mouth, t: f64) Mouth {
        var result: Mouth = undefined;
        for (0..4) |i| {
            result.hz[i] = lerp(start.hz[i], b.hz[i], t);
            result.gain[i] = lerp(start.gain[i], b.gain[i], t);
        }
        return result;
    }
};
const a = Mouth{ .hz = .{ 820, 1340, 2670, 3550 }, .gain = .{ 1, 0.66, 0.21, 0.09 } };
const i_ = Mouth{ .hz = .{ 290, 2380, 3120, 3660 }, .gain = .{ 0.84, 0.36, 0.28, 0.12 } };
const u = Mouth{ .hz = .{ 315, 755, 2360, 3230 }, .gain = .{ 0.92, 0.45, 0.13, 0.055 } };
const e = Mouth{ .hz = .{ 525, 1570, 2580, 3500 }, .gain = .{ 0.84, 0.48, 0.19, 0.085 } };
const o = Mouth{ .hz = .{ 560, 920, 2490, 3400 }, .gain = .{ 1, 0.61, 0.16, 0.07 } };
const eh = Mouth{ .hz = .{ 550, 1940, 2690, 3640 }, .gain = .{ 0.95, 0.47, 0.22, 0.13 } };
const m = Mouth{ .hz = .{ 255, 1060, 2200, 3110 }, .gain = .{ 0.57, 0.075, 0.05, 0.03 } };
const n = Mouth{ .hz = .{ 285, 1610, 2540, 3430 }, .gain = .{ 0.59, 0.13, 0.09, 0.04 } };
const l = Mouth{ .hz = .{ 385, 1130, 2720, 3540 }, .gain = .{ 0.65, 0.23, 0.13, 0.07 } };

fn vowel(rime: Rime, t: f64) Mouth {
    return switch (rime) {
        .a => a,
        .i => i_,
        .u => u,
        .e => e,
        .ai => a.to(i_, (t - 0.24) / 0.64),
        .ei => eh.to(i_, (t - 0.20) / 0.62),
        .ao => a.to(u, (t - 0.27) / 0.68),
        .wo => u.to(o, (t - 0.10) / 0.39),
        .ua => u.to(a, (t - 0.14) / 0.39),
        .iao => i_.to(a, t / 0.34).to(u, (t - 0.42) / 0.50),
        .iou => i_.to(o, t / 0.31).to(u, (t - 0.38) / 0.50),
        .an => a.to(n, (t - 0.53) / 0.32),
        .ian => i_.to(eh, t / 0.32).to(n, (t - 0.57) / 0.31),
    };
}

fn pitch(tone: u8, t: f64) f64 {
    return switch (tone) {
        1 => lerp(182, 175, t),
        2 => if (t < 0.27) lerp(141, 129, t / 0.27) else lerp(129, 190, (t - 0.27) / 0.73),
        3 => if (t < 0.63) lerp(138, 94, t / 0.63) else lerp(94, 128, (t - 0.63) / 0.37),
        4 => lerp(198, 98, (t - 0.07) / 0.83),
        else => lerp(148, 127, t),
    };
}

const Resonator = struct {
    re: f64 = 0,
    im: f64 = 0,

    fn apply(self: *Resonator, hz: f64, decay: f64, source: f64) f64 {
        const angle = (2.0 * std.math.pi / @as(f64, rate)) * hz;
        const cos = decay * @cos(angle);
        const sin = decay * @sin(angle);
        const x = self.re + source;
        self.re = x * cos - self.im * sin;
        self.im = x * sin + self.im * cos;
        return self.im;
    }
};

const Unit = struct {
    s: Syllable,
    frames: usize = 0,

    pub fn render(self: Unit, bytes: []u8) void {
        if (self.s.onset == .pause) {
            @memset(bytes, 0);
            return;
        }
        const onset = self.s.onset;
        const hold: f64 = switch (onset) {
            .m, .n => 0.24,
            .l => 0.18,
            .b, .d => 0.09,
            .p, .t, .h, .x => 0.26,
            else => 0,
        };
        const voiced = switch (onset) {
            .m, .n, .l, .open => true,
            else => false,
        };
        var tract: [4]Resonator = @splat(.{});
        var hiss: Resonator = .{};
        var phase: f64 = 0.83;
        var random: u32 = 29;
        for (0..self.frames) |idx| {
            const t = @as(f64, @floatFromInt(idx)) / @as(f64, @floatFromInt(self.frames));
            const v = @max(0, (t - hold) / (1 - hold));
            const target = vowel(self.s.rime, v);
            const mouth = switch (onset) {
                .m => m.to(target, (t - hold + 0.04) / 0.155),
                .n => n.to(target, (t - hold + 0.04) / 0.145),
                .l => l.to(target, (t - hold + 0.04) / 0.13),
                .b, .p => u.to(target, v / 0.15),
                .d, .t => n.to(target, v / 0.115),
                else => target,
            };
            random = random *% 1664525 +% 1013904223;
            const noise = @as(f64, @floatFromInt(random >> 16)) / 32768.0 - 1;
            const f0 = pitch(self.s.tone, t);
            phase += f0 * (1 + 0.015 * noise) / rate;
            const pulse: f64 = if (phase >= 1) 1 else 0;
            phase -= pulse;
            const glottis = if (voiced) @as(f64, 1) else ease(v / 0.05);
            const air: f64 = if (voiced) 0 else (1 - ease((t - hold + 0.05) / 0.12));
            const source = glottis * (pulse + 0.005 * noise) + 0.072 * air * noise;
            var signal: f64 = 0;
            const decay = [_]f64{ 0.989, 0.985, 0.978, 0.971 };
            for (&tract, 0..) |*filter, j| {
                const sign: f64 = if (j % 2 == 0) 1 else -1;
                signal += sign * mouth.gain[j] * filter.apply(mouth.hz[j], decay[j], source);
            }
            if (onset == .x) signal += air * 0.20 * hiss.apply(4450, 0.87, noise);
            if (onset == .b or onset == .d or onset == .p or onset == .t)
                signal += 0.45 * noise * ease((t - 0.03) / 0.01) * (1 - ease((t - 0.04) / 0.035));
            const amp: f64 = if (self.s.tone == 0) 0.76 else 1;
            const fade = ease(t / 0.055) * (1 - ease((t - 0.78) / 0.21));
            const sample = signal * fade * amp * 0.69;
            const code: i16 = @intFromFloat(30000 * sample / @sqrt(1 + sample * sample));
            std.mem.writeInt(i16, bytes[2 * idx ..][0..2], code, .little);
        }
    }
};
