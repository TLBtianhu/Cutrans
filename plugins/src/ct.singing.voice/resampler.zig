//! Pitch synchronous overlap-add in absolute sample coordinates. Source
//! position controls pronunciation and timing. Pulse spacing controls F0.
//! Every page uses the same pulse origin, even after a random seek.
const std = @import("std");
const lib = @import("bank.zig");
const vocal = @import("vocal.zig");
const jp = @import("pronunciation.zig");
const s = @import("signals.zig");
const f = s.f;
const d = s.d;
const idx = s.idx;
// Pages lie on one absolute grid, so a seek repeats the same arithmetic.
const chunk = 1024;
const soft = s.smooth;
const clamp = s.clamp;
// Locate the audible consonant in a VCV recording. Scan the short interval
// before the alignment point until the preceding voiced vowel becomes stable.
// A voiced onset has no obvious noise boundary. In that case keep a minimum
// transition according to the articulation, without playing all the pre-roll.
fn adaptiveLead(voice: lib.Voice, lyric: []const u8, speed: f32, previous: f32, lead: f32) f32 {
    const text = voice.alias;
    if (text.len < 3 or text[1] != ' ' or std.mem.findScalar(u8, "aiueon", text[0]) == null) return lead;
    const mora = jp.mora(lyric);
    const first = if (mora.len >= 3) mora[0..3] else "";
    const vowel = first.len != 0 and std.mem.find(u8, "あいうえおん", first) != null;
    const hiss = first.len != 0 and std.mem.find(u8, "さしすせそざじずぜぞつちふはひへほ", first) != null;
    const burst = first.len != 0 and std.mem.find(u8, "たてとかきくけこぱぴぷぺぽだぢづでど", first) != null;
    const row = voice.row;
    const hz = f(row.rate);
    const start = @max(row.begin, row.anchor - 0.145 * hz);
    var k = voice.preceding(row.anchor) + 1;
    var found = false;
    var earliest = row.anchor;
    // The CT data belongs to a caller. Keep even malformed mark tables bounded.
    for (0..128) |_| {
        if (k == 0) break;
        k -= 1;
        const mark = voice.marks[k];
        if (!(mark.center >= start and mark.center <= row.anchor)) break;
        if (mark.voiced < 0.52 or mark.rms < @max(0.003, row.level * 0.095)) {
            earliest = mark.center;
            found = true;
        } else if ((earliest - mark.center) > hz * (if (found) @as(f32, 0.013) else 0.033)) break;
    }
    const minimum: f32 = if (vowel) 0.026 else if (hiss) 0.072 else if (burst) 0.058 else 0.049;
    const wanted = @max(minimum, (row.anchor - earliest) / hz + 0.011) / speed;
    const reserve: f32 = if (hiss) 0.62 else if (burst) 0.55 else if (vowel) 0.36 else 0.47;
    return @min(lead, @min(previous * reserve, wanted));
}

pub const Line = struct {
    voice: lib.Voice,
    lead: f32,
    cross: f32,
    speed: f32,
    trimmed: f32 = 0,
    // The Cut is prepared without opening a voicebank. These bounds
    // include every possible take, even when the next alias is missing.
    pub fn leadLimit(part: *const vocal.Part, i: usize, prev: ?*const vocal.Note) f32 {
        const n = &part.notes[i];
        return if (prev) |v|
            @min(0.185, @as(f32, @floatCast(v.duration)) * 0.71)
        else if (i > 0 and (part.notes[i - 1].rest() or part.notes[i - 1].level <= 0))
            @min(0.195, @as(f32, @floatCast(n.start - part.notes[i - 1].start)) * 0.71)
        else if (i > 0)
            clamp(@floatCast(n.start - part.notes[i - 1].end()), 0, 0.195)
        else
            0.195;
    }
    pub fn linkedEndLimit(duration: f32) f32 {
        return duration + 0.11;
    }
    pub fn prepare(part: *const vocal.Part, bank: *const lib.Bank, i: usize) ?Line {
        const n = &part.notes[i];
        const prev = part.before(i);
        const voice = jp.resolve(bank, n.lyric, n.alias, if (prev) |v| v.lyric else "", n.color, n.style) orelse return null;
        const row = voice.row;
        const pre = (row.anchor - row.begin) / f(row.rate);
        const overlap = (row.overlap - row.begin) / f(row.rate);
        const speed = n.consonant * part.params.speed;
        // A VCV may contain hundreds of milliseconds of the preceding
        // vowel. Trim that vowel first. Do not pitch up a short consonant.
        // Even a short written stop should retain a closure. The rest
        // does not supply a vowel or a slide into the next consonant.
        const available = leadLimit(part, i, prev);
        const nominal = @min(if (n.lead_ms) |ms| ms * 0.001 else pre / speed, available);
        const trim = part.params.vcv_trim;
        const candidate = if (prev != null and n.lead_ms == null and trim > 0)
            adaptiveLead(voice, n.lyric, speed, @floatCast(prev.?.duration), nominal)
        else
            nominal;
        const lead = nominal + (candidate - nominal) * trim;
        // A hand-timed VCV keeps the recording at natural speed while
        // the removed prefix still consists of the preceding vowel. Only
        // compress the remaining consonant if the target is shorter.
        const real_speed = if (n.lead_ms != null and lead > 0.001) manual: {
            const onset = if (prev) |v| adaptiveLead(voice, n.lyric, speed, @floatCast(v.duration), pre / speed) else pre / speed;
            const retained = clamp(lead, onset, pre / speed);
            break :manual clamp(speed * retained / lead, 0.35, 3);
        } else if (pre < 0.145 and nominal > 0.01) @min(speed * 1.62, pre / nominal) else speed;
        const overlap_duration = clamp(overlap / @max(speed, 0.1), 0.0035, 0.062);
        const cross = if (prev != null) @max(0.004, @min(overlap_duration, lead * 0.54 + 0.005)) else @min(overlap_duration, 0.012);
        return .{ .voice = voice, .lead = lead, .cross = cross, .speed = real_speed, .trimmed = nominal - lead };
    }
    pub const Window = struct {
        finish: f32,
        release: f32,

        pub fn shape(w: Window, line: *const Line, t: f32) f32 {
            const up = soft((t + line.lead) / line.cross);
            const down = soft((w.finish - t) / w.release);
            return @sqrt(up * down);
        }
    };

    /// A following consonant can start during the preceding vowel. The
    /// observer and renderer must use the same crossfade and end time.
    pub fn window(self: *const Line, part: *const vocal.Part, bank: *const lib.Bank, i: usize) Window {
        return self.takeWindow(part, bank, part.take(i));
    }
    pub fn takeWindow(self: *const Line, part: *const vocal.Part, bank: *const lib.Bank, take: vocal.Take) Window {
        const origin = part.notes[take.head].start;
        const duration = take.length(part);
        var finish = duration;
        var release = @min(duration * 0.36, 0.026);
        if (part.after(take.tail)) |following| {
            if (following.level > 0) if (Line.prepare(part, bank, take.tail + 1)) |next| {
                finish = @min(linkedEndLimit(duration), @as(f32, @floatCast(following.start - origin)) - next.lead + next.cross);
                release = @min(next.cross, finish + self.lead);
            };
        }
        return .{ .finish = finish, .release = release };
    }
    pub fn fixedDuration(self: *const Line, duration: f32) f32 {
        const r = self.voice.row;
        return clamp((r.fixed - r.anchor) / (f(r.rate) * self.speed), 0, @max(0.003, duration * 0.66));
    }
    pub fn normalization(self: *const Line) f32 {
        return clamp(0.155 / @max(0.025, self.voice.row.level), 0.37, 2.45);
    }
    pub fn consonantMultiplier(fixed: f32, t: f32, strength: f32) f32 {
        const consonant = clamp(1 - soft((t - fixed + 0.025) / 0.045), 0, 1);
        return 1 + consonant * (strength - 1);
    }
    fn source(line: *const Line, t: f32, duration: f32, fixed: f32) f32 {
        const r = line.voice.row;
        const hz = f(r.rate);
        if (t <= fixed) return clamp(r.anchor + t * hz * line.speed, r.begin, r.end - 1);
        const start = r.anchor + fixed * hz * line.speed;
        const end = @max(start, r.end - @min(0.021 * hz, (r.end - start) * 0.18));
        const left = @max(0.001, duration - fixed);
        const take = @min(end - start, 1.14 * left * hz);
        return start + clamp((t - fixed) / left, 0, 1) * take;
    }
};
/// All accumulation is private to one note and one bounded page. Sample
/// memory belongs to the caller. No allocation or mutable plugin state.
const Accum = struct {
    wet: [chunk]f32 = undefined,
    weight: [chunk]f32 = undefined,
    periodic: [chunk]f32 = undefined,
    fn reset(buf: *Accum, lo: usize, hi: usize) void {
        @memset(buf.wet[lo..hi], 0);
        @memset(buf.weight[lo..hi], 0);
        @memset(buf.periodic[lo..hi], 0);
    }
    fn grain(buf: *Accum, line: *const Line, rate: f32, pos: f32, center: f64, step: f32, formant: f32, lo: usize, hi: usize) void {
        @setFloatMode(.optimized);
        const voice = &line.voice;
        const j = voice.preceding(pos);
        const a = voice.marks[j];
        const b = voice.marks[j + 1];
        const fraction = soft((pos - a.center) / @max(1, b.center - a.center));
        const mix = a.voiced + (b.voiced - a.voiced) * fraction;
        if (mix < 0.01) return;
        const scale = f(voice.row.rate) / rate * formant;
        const period = a.period + (b.period - a.period) * fraction;
        const radius = clamp(period / scale, step * 1.04, step * 1.46);
        const from = @max(lo, idx(@ceil(center - radius)));
        const end = @min(hi, idx(@ceil(center + radius)));
        if (end <= from) return;
        const inv = 1 / radius;
        for (from..end) |k| {
            const shift: f32 = @floatCast(d(k) - center);
            const x = 1 - @abs(shift) * inv;
            // Raised cubic with a zero derivative at both ends.
            const window = x * x * (3 - 2 * x);
            const x1 = voice.at(a.center + scale * shift);
            const x2 = voice.at(b.center + scale * shift);
            const sample = x1 + (x2 - x1) * fraction;
            buf.wet[k] += sample * window;
            buf.weight[k] += window;
            buf.periodic[k] += mix * window;
        }
    }
};
pub const Report = struct { seen: usize = 0, missing: usize = 0 };
/// Mono samples from frame `first`. Any split of a range gives the same sound.
pub fn render(part: *const vocal.Part, bank: *const lib.Bank, first: f64, out: []f32) Report {
    var report = Report{};
    var whole: [chunk]f32 = undefined;
    var written: usize = 0;
    while (written < out.len) {
        const at = first + d(written);
        const start = @floor(at / chunk) * chunk;
        const skip = idx(at - start);
        const n = @min(chunk - skip, out.len - written);
        page(part, bank, start, &whole, &report);
        @memcpy(out[written..][0..n], whole[skip..][0..n]);
        written += n;
    }
    return report;
}
fn page(part: *const vocal.Part, bank: *const lib.Bank, page_start: f64, out: []f32, report: *Report) void {
    @memset(out, 0);
    const frames = out.len;
    const rate = part.rate;
    const found = vocal.find(part.notes, page_start / rate - 0.111);
    if (found == part.notes.len) return;
    const start = part.take(found).head;

    var work: Accum = undefined;
    for (start..part.notes.len) |i| {
        const n = &part.notes[i];
        if (n.start * rate >= page_start + d(frames) + 0.2 * rate) break;
        if (n.level <= 0 or n.rest() or part.tied(i)) continue;
        const take = part.take(i);
        const line = Line.prepare(part, bank, i) orelse {
            report.missing += 1;
            continue;
        };
        const duration = take.length(part);
        const fixed_sec = line.fixedDuration(@floatCast(n.duration));
        var formant = @exp2(clamp(part.params.formant + n.formant, -16, 16) / 12);
        const onset = n.start * rate - page_start;
        const from = idx(@ceil(onset - line.lead * rate));
        const span = line.takeWindow(part, bank, take);
        const finish = span.finish;
        const until = @min(frames, idx(@ceil(onset + finish * rate)));
        if (from >= until) continue;
        report.seen += 1;
        work.reset(from, until);
        // Anchor phase at the consonant start. Use f64 for integration so
        // a page boundary cannot cause accumulated phase to drift.
        var pulse: f64 = -@as(f64, line.lead) * rate;
        var pitch_index = i;
        const latest = @min(finish * rate + 3800, d(until) - onset + 3800);
        while (pulse < latest) {
            const absolute = n.start + pulse / rate;
            const last = pitch_index;
            take.advance(part, &pitch_index, absolute);
            if (pitch_index != last) formant = @exp2(clamp(part.params.formant + part.notes[pitch_index].formant, -16, 16) / 12);
            const value = part.tone(pitch_index, absolute);
            const step = clamp(rate / s.hz(value), 22, 1600);
            const center = pulse + onset;
            if (center + 1.5 * step >= f(from) and center - 1.5 * step < f(until)) {
                const source = line.source(@floatCast(pulse / rate), duration, fixed_sec);
                work.grain(&line, part.rate, source, center, step, formant, from, until);
            }
            pulse += step;
            if (center > f(until) + 1.5 * step + 4) break;
        }
        const norm = line.normalization();
        var gain_index = i;
        for (from..until) |k| {
            const t: f32 = @floatCast((d(k) - onset) / rate);
            const shape = span.shape(&line, t);
            const norm_w = 1 / @max(0.0001, work.weight[k]);
            const periodic = clamp(work.periodic[k] * norm_w, 0, 1);
            var v = work.wet[k] * norm_w;
            if (periodic < 0.999) {
                const pos = line.source(t, duration, fixed_sec);
                const direct = line.voice.at(pos);
                const detail = Line.consonantMultiplier(fixed_sec, t, part.params.articulation);
                v = v * periodic + (1 - periodic) * direct * detail;
            }
            const absolute = (page_start + d(k)) / rate;
            take.advance(part, &gain_index, absolute);
            const level = v * (part.params.level * take.gain(part, gain_index, absolute) * norm) * shape;
            out[k] += if (std.math.isFinite(level)) clamp(level, -3, 3) else 0;
        }
    }
}
