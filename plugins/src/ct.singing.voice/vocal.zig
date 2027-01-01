//! What is sung: notes in seconds, pitch in MIDI semitones, bends in cents.
const std = @import("std");
const s = @import("signals.zig");
const jp = @import("pronunciation.zig");
pub const S = []const u8;

pub const Point = struct { time: f64, cents: f32 };
pub const Link = enum {
    auto,
    legato,
    detached,
    tie,

    /// How long a gap may be and still be sung through. Continuing one
    /// recording (tie) is a separate, stricter decision made by canTie.
    fn limitMs(link: Link) ?f64 {
        return switch (link) {
            .auto, .tie => 35,
            .legato => 85,
            .detached => null,
        };
    }
};
pub fn isRest(lyric: S) bool {
    return lyric.len == 0 or std.mem.eql(u8, lyric, "R") or std.mem.eql(u8, lyric, "休");
}
pub const Note = struct {
    start: f64,
    duration: f64,
    lyric: S,
    pitch: f32,
    alias: S = "",
    color: jp.Color = .plain,
    style: jp.Style = .auto,
    link: Link = .auto,
    level: f32 = 1,
    consonant: f32 = 1,
    /// Milliseconds of consonant before the beat. Null reads the voicebank.
    lead_ms: ?f32 = null,
    formant: f32 = 0,
    slide_ms: f32 = 35,
    attack_cents: f32 = 0,
    tail_cents: f32 = 0,
    vibrato_cents: f32 = 0,
    vibrato_hz: f32 = 5.45,
    vibrato_start: f32 = 0.57,
    points: []const Point = &.{},

    pub fn end(n: *const Note) f64 {
        return n.start + n.duration;
    }
    pub fn rest(n: *const Note) bool {
        return isRest(n.lyric);
    }
    fn silent(n: *const Note) bool {
        return n.rest() or n.level <= 0;
    }
};
/// The first note that ends after `time`.
pub fn find(notes: []const Note, time: f64) usize {
    var first: usize = 0;
    var last = notes.len;
    while (first < last) {
        const mid = (first + last) / 2;
        if (notes[mid].end() <= time) first = mid + 1 else last = mid;
    }
    return first;
}
fn bend(points: []const Point, time: f64) f32 {
    if (points.len == 0) return 0;
    var i: usize = 0;
    while (i < points.len and points[i].time <= time) i += 1;
    if (i == 0) return points[0].cents;
    if (i == points.len) return points[i - 1].cents;
    const a = points[i - 1];
    const b = points[i];
    return a.cents + (b.cents - a.cents) * s.smooth(@floatCast((time - a.time) / (b.time - a.time)));
}
pub const Params = struct {
    level: f32 = 1,
    transpose: f32 = 0,
    formant: f32 = 0,
    vibrato: f32 = 1,
    speed: f32 = 1,
    articulation: f32 = 1,
    vcv_trim: f32 = 0.72,
};
/// One recorded onset may carry several written notes. They share one pulse
/// train, rebuilt from its onset, so a seek lands on the same phase.
pub const Take = struct {
    head: usize,
    tail: usize,
    pub fn length(t: Take, p: *const Part) f32 {
        const n = &p.notes[t.head];
        return @floatCast(if (t.head == t.tail) n.duration else p.notes[t.tail].end() - n.start);
    }
    pub fn advance(t: Take, p: *const Part, cursor: *usize, absolute: f64) void {
        while (cursor.* < t.tail and absolute >= p.notes[cursor.* + 1].start) cursor.* += 1;
    }
    /// The level of the note sounding now, with a short ramp between notes.
    pub fn gain(t: Take, p: *const Part, i: usize, absolute: f64) f32 {
        const n = &p.notes[i];
        if (i == t.head or absolute >= n.start + 0.003) return n.level;
        return std.math.lerp(p.notes[i - 1].level, n.level, s.smooth(@floatCast((absolute - n.start) / 0.003)));
    }
};
pub const Part = struct {
    notes: []const Note,
    params: Params = .{},
    rate: f32 = 48000,

    /// A tie sings on only when the vowel really continues. After an edit in
    /// between it falls back to a new syllable instead of dropping one.
    pub fn tied(p: *const Part, i: usize) bool {
        if (i == 0) return false;
        const n = &p.notes[i];
        const prev = &p.notes[i - 1];
        if (n.link != .tie or n.silent() or prev.silent() or n.alias.len != 0) return false;
        if (@abs(n.start - prev.end()) > 1.0 / 48000.0 + 1e-9) return false;
        const vowel = jp.vowel(prev.lyric);
        if (vowel[0] == '-' or vowel[0] != jp.vowel(n.lyric)[0]) return false;
        const mora = jp.mora(n.lyric);
        return std.mem.eql(u8, jp.mora(prev.lyric), mora) or (mora.len == 3 and std.mem.find(u8, "あいうえおん", mora) != null);
    }
    pub fn take(p: *const Part, i: usize) Take {
        var t = Take{ .head = i, .tail = i };
        while (p.tied(t.head)) t.head -= 1;
        while (t.tail + 1 < p.notes.len and p.tied(t.tail + 1)) t.tail += 1;
        return t;
    }
    pub fn before(p: *const Part, i: usize) ?*const Note {
        if (i == 0 or p.notes[i].silent() or p.notes[i - 1].silent()) return null;
        const prev = &p.notes[i - 1];
        const n = &p.notes[i];
        const through = prev.end() + (n.link.limitMs() orelse return null) * 0.001;
        return if (n.start <= through or s.sameTime(n.start, through)) prev else null;
    }
    pub fn after(p: *const Part, i: usize) ?*const Note {
        if (i + 1 >= p.notes.len) return null;
        return if (p.before(i + 1) != null) &p.notes[i + 1] else null;
    }
    /// The sung pitch, as heard and as drawn over the notes.
    pub fn tone(p: *const Part, i: usize, absolute: f64) f32 {
        const n = &p.notes[i];
        const t: f32 = @floatCast(absolute - n.start);
        const length: f32 = @floatCast(n.duration);
        var note = n.pitch;
        if (p.before(i)) |prev| {
            const reach = s.clamp(n.slide_ms * 0.001, 0.002, @min(@as(f32, @floatCast(prev.duration)) * 0.75, length * 0.72));
            const join: f32 = @floatCast(0.5 * (n.start - prev.end()));
            if (t + join < reach * 0.52 and n.slide_ms > 0) note = prev.pitch + (n.pitch - prev.pitch) * s.smooth((t + join) / reach + 0.48);
        }
        if (p.after(i)) |next| {
            const reach = s.clamp(next.slide_ms * 0.001, 0.002, @min(@as(f32, @floatCast(next.duration)) * 0.72, length * 0.75));
            const join: f32 = @floatCast(0.5 * (next.start - n.end()));
            if (length - t + join < reach * 0.48 and next.slide_ms > 0) note += (next.pitch - n.pitch) * s.smooth((t - length - join) / reach + 0.48);
        }
        const attack = 1 - s.smooth(t / @min(0.11, length * 0.67));
        const tail = s.smooth((t - length) / @min(0.088, length * 0.33) + 1);
        const age = @max(0, t - n.vibrato_start * length);
        const depth = s.smooth(age / @min(0.11, length * 0.32));
        const vibrato = p.params.vibrato * n.vibrato_cents * depth * @sin(2 * std.math.pi * age * n.vibrato_hz);
        const cents = n.attack_cents * attack + n.tail_cents * tail + vibrato + bend(n.points, absolute - n.start);
        return s.clamp(note + 0.01 * cents + p.params.transpose, 24, 95);
    }
};
test "a tie needs the same vowel right after" {
    const t = std.testing;
    var notes = [_]Note{ .{ .start = 0, .duration = 1, .lyric = "ka", .pitch = 60 }, .{ .start = 1, .duration = 1, .lyric = "あ", .pitch = 62, .link = .tie }, .{ .start = 2, .duration = 1, .lyric = "い", .pitch = 62, .link = .tie } };
    const p = Part{ .notes = &notes };
    try t.expect(p.tied(1) and !p.tied(2));
    try t.expectEqual(Take{ .head = 0, .tail = 1 }, p.take(1));
    try t.expectApproxEqAbs(@as(f32, 60), p.tone(0, 0.5), 1e-4);
    try t.expectApproxEqAbs(@as(f32, 61), p.tone(0, 1), 0.2);
    notes[1].start = 1.1;
    try t.expect(!p.tied(1));
}
test "bends follow their points" {
    const pts = [_]Point{ .{ .time = 0.1, .cents = -100 }, .{ .time = 0.3, .cents = 100 } };
    try std.testing.expectEqual(@as(f32, -100), bend(&pts, 0));
    try std.testing.expectApproxEqAbs(@as(f32, 0), bend(&pts, 0.2), 1e-4);
    try std.testing.expectEqual(@as(f32, 100), bend(&pts, 9));
}
