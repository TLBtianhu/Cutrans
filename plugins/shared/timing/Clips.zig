//! Playback, actions and the editor share clip timing and identity rules.
const std = @import("std");
const ct = @import("cutrans");
pub const Grid = @import("Grid.zig");
const V = ct.Value;
const Call = ct.Call;
const Operation = enum { split, toggle, move, key };

pub fn f(i: anytype) f64 {
    return @floatFromInt(i);
}

pub const Kind = enum { av, video, image, audio, empty };
pub fn source(c: Call, id: u64) ?Kind {
    if (id == 0) return .empty;
    const fmt = c.format(id) orelse return null;
    inline for (.{ Kind.av, Kind.video, Kind.image, Kind.audio }) |kind| {
        if (ct.equal(fmt, "ct." ++ @tagName(kind))) return kind;
    }
    return null;
}

/// A split stores the cut directly as the next clip's start, and stores
/// cut - start as the left duration. Adding it back can land on either
/// neighbour of the cut. Only share an edge if subtraction matches exactly.
pub fn stop(c: Call, clips: V, index: usize) f64 {
    return clipStop(c, clips, c.at(clips, index), index);
}

pub fn clipStop(c: Call, clips: V, p: V, position: ?usize) f64 {
    const start = c.number(p, "start");
    const duration = c.number(p, "duration");
    const rounded = start + duration;
    // A keyed read need not depend on ordering when the sum is unambiguous.
    if (std.math.nextAfter(f64, rounded, start) - start != duration and
        std.math.nextAfter(f64, rounded, std.math.inf(f64)) - start != duration) return rounded;
    const index = position orelse c.index(clips, c.get(p, "$id")) orelse return rounded;
    if (index + 1 >= c.count(clips)) return rounded;
    const cut = c.number(c.at(clips, index + 1), "start");
    return if (cut - start == duration) cut else rounded;
}

pub const Mapping = struct {
    start: f64,
    offset: f64,
    speed: f64,
    pub fn init(c: Call, p: V) Mapping {
        return .{ .start = c.number(p, "start"), .offset = c.number(p, "in"), .speed = c.number(p, "speed") };
    }
    pub fn time(m: Mapping, t: f64) f64 {
        return @mulAdd(f64, t - m.start, m.speed, m.offset);
    }
    pub fn within(m: Mapping, t: f64, start: f64, end: f64) f64 {
        // A slow clip or a large offset can round the last instant before
        // the cut to the excluded endpoint. Keep the source interval open.
        const at = m.time(t);
        const limit = m.time(end);
        return if (at < limit) at else std.math.nextAfter(f64, limit, m.time(start));
    }
    pub fn parent(m: Mapping, source_time: f64, start: f64, end: f64, parent_anchor: ?f64) ?f64 {
        if (start >= end) return null;
        // Several parent instants can round to the same source time. Reuse
        // the entry point only if its current forward mapping still agrees.
        if (parent_anchor) |t| {
            if (t >= start and t < end and m.within(t, start, end) == source_time) return t;
        }
        // Decide membership before dividing by speed. Rounding the last
        // representable source time back to stop must not turn it into a miss.
        const first = m.time(start);
        if (source_time == first) return start;
        if (source_time < first or source_time >= m.time(end)) return null;
        const at = @max(start, m.start + (source_time - m.offset) / m.speed);
        return if (at < end) at else std.math.nextAfter(f64, end, m.start);
    }
    pub fn position(m: Mapping, frame: i64) f64 {
        const x = m.time(@max(m.start, f(frame)));
        return if (@abs(x - @round(x)) < 1e-6) @round(x) else x;
    }
};

/// A cut changes which clip owns a timestamp, not the origin of the source
/// clock. Keep the origin only when every stored in point is reproduced
/// exactly. A trim, speed change, different source or gap starts a new clock.
pub const Clock = struct {
    previous: V = null,
    origin: Mapping = undefined,

    fn adjacent(c: Call, left: V, right: V) bool {
        return c.number(right, "start") - c.number(left, "start") == c.number(left, "duration") and
            c.number(left, "source") == c.number(right, "source") and
            c.number(left, "speed") == c.number(right, "speed");
    }

    pub fn next(clock: *Clock, c: Call, clip: V) Mapping {
        const local = Mapping.init(c, clip);
        if (clock.previous == null or !adjacent(c, clock.previous, clip) or clock.origin.time(local.start) != local.offset)
            clock.origin = local;
        clock.previous = clip;
        return clock.origin;
    }

    /// Navigation and splitting need just one clip. Walk back only as far
    /// as this continuous run can extend, then use the same rule as playback.
    pub fn at(c: Call, clips: V, clip: V, index: usize) Mapping {
        var first = index;
        var right = clip;
        while (first > 0 and c.number(right, "in") > 0) : (first -= 1) {
            const left = c.at(clips, first - 1);
            if (!adjacent(c, left, right)) break;
            right = left;
        }
        var clock: Clock = .{};
        for (first..index) |i| _ = clock.next(c, c.at(clips, i));
        return clock.next(c, clip);
    }
};

pub const Effect = enum { none, fade, wipe, slide, zoom, spin, iris, blinds, flash };
pub fn effect(c: ct.Call, p: ct.Value, leaving: bool) Effect {
    const name = c.slice(c.get(p, if (leaving) "leave" else "enter")) orelse return .none;
    return std.meta.stringToEnum(Effect, name) orelse .none;
}

pub const min_length = 0.00001;
pub const no_anchor = "所选位置不在片段内。请检查来源类型、转场或声音淡变时长，或选择片头、片尾";

/// Timing in the containing edit. These are local output seconds, even
/// when the source is trimmed or runs at a different speed.
pub fn anchor(c: Call, p: V, settings: V) ?f64 {
    if (c.matches(settings, "snapPoint", "start")) return 0;
    const length = c.number(p, "duration");
    if (c.matches(settings, "snapPoint", "end")) return length;
    const kind = source(c, @intFromFloat(c.number(p, "source"))) orelse return null;
    const sound = c.matches(settings, "snapPoint", "soundInEnd") or c.matches(settings, "snapPoint", "soundOutStart");
    const leaving = c.matches(settings, "snapPoint", "leaveStart") or c.matches(settings, "snapPoint", "soundOutStart");
    if (sound) {
        if (kind == .image or kind == .video) return null;
    } else {
        if (kind == .audio or c.matches(p, if (leaving) "leave" else "enter", "none")) return null;
    }
    const span = if (sound) c.number(p, if (leaving) "soundOut" else "soundIn") else c.number(p, if (leaving) "leaveTime" else "enterTime");
    if (span <= 0 or span > length) return null;
    return if (leaving) length - span else span;
}

pub fn moveLimit(c: Call, v: V, p: V) f64 {
    const project = c.number(v, "duration");
    const length = c.number(p, "duration");
    const limit = project - length;
    const start = c.number(p, "start");
    // A clip already extending past the project may be pulled back into it.
    if (start > limit or limit <= 0) return start;
    // 0.58 - 0.08 rounds below 0.5, although 0.5 + 0.08 ends at 0.58.
    // Only try the next value when the subtraction actually rounded down.
    if (project - limit <= length) return limit;
    const next = std.math.nextAfter(f64, limit, project);
    return if (next + length == project) next else limit;
}

pub fn alignBeat(c: Call, v: V, args: V) V {
    const grid = Grid.fromView(c, args);
    const bar = c.number(args, "bar");
    const beat = c.number(args, "beat");
    const at = grid.at(bar, beat) orelse return c.fail("小节内拍号从 1 起算，不能跨到下一小节");
    const track = c.get(args, "track");
    const clip = c.get(args, "clip");
    const row = c.byKey(c.get(v, "tracks"), c.text(track) orelse return c.fail("请选择轨道")) orelse return c.fail("找不到指定轨道");
    const p = c.byKey(c.get(row, "clips"), c.text(clip) orelse return c.fail("请选择片段")) orelse return c.fail("找不到指定片段");
    const offset = anchor(c, p, args) orelse return c.fail(no_anchor);
    var start = at - offset;
    // The ruler uses beat * (60 / bpm), so beat 3 at 100 BPM falls one
    // double below 1.8. At the origin only, check the unrounded beat length.
    if (start < 0 and at == std.math.nextAfter(f64, offset, -std.math.inf(f64))) {
        const beats = (bar - 1) * f(grid.beats_per_bar) + (beat - 1);
        if (grid.origin + beats * 60 / grid.bpm == offset) start = 0;
    }
    if (start < 0 or start > moveLimit(c, v, p)) return c.fail("对齐后超出时间线范围，请调整小节、拍或时间线长度");
    return apply(c, v, track, clip, start, .move);
}

pub fn apply(c: Call, v: V, track_id: V, clip_id: V, t: f64, op: Operation) V {
    const tracks = c.get(v, "tracks");
    const track_key = c.text(track_id) orelse return c.fail("找不到指定轨道");
    const track = c.byKey(tracks, track_key) orelse return c.fail("找不到指定轨道");
    const clips = c.get(track, "clips");
    const out = c.clone(v) orelse return c.fail("无法创建编辑副本");
    const updated = c.clone(tracks) orelse return c.fail("无法创建编辑副本");
    const row = c.clone(track) orelse return c.fail("无法创建编辑副本");
    c.put(out, "tracks", updated);
    c.setByKey(updated, track_key, row);
    if (op == .toggle) {
        if (!c.putBool(row, "muted", c.number(track, "muted") == 0)) return null;
        return out;
    }
    const clip_key = c.text(clip_id) orelse return c.fail("找不到指定片段");
    const p = c.byKey(clips, clip_key) orelse return c.fail("找不到指定片段");
    if (op == .split) {
        c.put(row, "clips", split(c, clips, p, clip_id, t) orelse return null);
        return out;
    }
    const result = c.clone(clips) orelse return c.fail("无法创建编辑副本");
    const changed = c.clone(p) orelse return c.fail("无法创建编辑副本");
    if (op == .key) {
        const keys = c.get(p, "keys");
        const start = c.number(p, "start");
        if (t < start or t >= @min(clipStop(c, clips, p, null), c.number(v, "duration"))) return c.fail("请把播放头移到这个片段里");
        const at = t - start;
        const next = c.array() orelse return c.fail("无法添加关键帧");
        var i: usize = 0;
        while (i < c.count(keys)) : (i += 1) {
            const existing = c.at(keys, i);
            const local = c.number(existing, "t");
            if (local == at or start + local == t) return v;
            if (local > at) break;
            c.append(next, existing);
        }
        const key = c.object() orelse return c.fail("无法添加关键帧");
        if (!c.putNumber(key, "t", at)) return null;
        inline for (.{ "x", "y", "scale", "angle", "opacity" }, .{ 0, 0, 1, 0, 1 }) |field, default| {
            if (!c.putNumber(key, field, ct.audio.curveValue(c, keys, field, at, default))) return null;
        }
        c.append(next, key);
        while (i < c.count(keys)) : (i += 1) c.append(next, c.at(keys, i));
        c.put(changed, "keys", next);
    } else if (!c.putNumber(changed, "start", t)) return c.fail("无法移动片段");
    c.setByKey(result, clip_key, changed);
    c.put(row, "clips", result);
    return out;
}

fn split(c: Call, clips: V, p: V, id: V, t: f64) V {
    const ci = c.index(clips, id) orelse return c.fail("找不到指定片段");
    if (c.count(clips) >= 1024) return c.fail("每轨最多容纳 1024 段");
    const left = t - c.number(p, "start");
    const right = clipStop(c, clips, p, ci) - t;
    if (left < min_length or right < min_length) return c.fail("切点须在片段内部");
    const bad = "无法创建分割片段";
    const head = c.clone(p) orelse return c.fail(bad);
    const tail = c.clone(p) orelse return c.fail(bad);
    const result = c.array() orelse return c.fail(bad);
    c.put(tail, "$id", null);
    if (!c.putNumber(head, "duration", left) or !c.putNumber(tail, "duration", right) or !c.putNumber(tail, "start", t) or
        !c.putNumber(tail, "in", Clock.at(c, clips, p, ci).time(t))) return c.fail(bad);
    // A hard cut. The outer ends alone keep their transitions.
    const none = c.str("none") orelse return c.fail(bad);
    const zero = c.num(0) orelse return c.fail(bad);
    c.put(head, "leave", none);
    c.put(head, "soundOut", zero);
    c.put(tail, "enter", none);
    c.put(tail, "soundIn", zero);
    const keys = c.get(p, "keys");
    const later = c.array() orelse return c.fail(bad);
    for (0..c.count(keys)) |i| {
        const key = c.clone(c.at(keys, i)) orelse return c.fail(bad);
        if (!c.putNumber(key, "t", c.number(key, "t") - left)) return c.fail(bad);
        c.append(later, key);
    }
    c.put(tail, "keys", later);
    for (0..c.count(clips)) |i| {
        if (i == ci) {
            c.append(result, head);
            c.append(result, tail);
        } else c.append(result, c.at(clips, i));
    }
    return result;
}
