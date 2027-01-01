//! Evaluate control automation, then compose motion from each part to its
//! ancestors. Per-call samples never become playback or project state.
const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const C = ct.Call;
pub const max = 128;
pub const Poses = [max]Pose;
pub const Trial = struct { control: ?ct.String = null, value: f64 = 0, rest: bool = false };
pub const Point = struct { x: f64, y: f64 };
pub const Mat = struct {
    a: f64 = 1,
    b: f64 = 0,
    c: f64 = 0,
    d: f64 = 1,
    x: f64 = 0,
    y: f64 = 0,
    fn mul(p: Mat, q: Mat) Mat {
        return .{ .a = p.a * q.a + p.c * q.b, .b = p.b * q.a + p.d * q.b, .c = p.a * q.c + p.c * q.d, .d = p.b * q.c + p.d * q.d, .x = p.a * q.x + p.c * q.y + p.x, .y = p.b * q.x + p.d * q.y + p.y };
    }
    pub fn back(m: Mat) ?Mat {
        const det = m.a * m.d - m.b * m.c;
        if (@abs(det) < 1e-12 or !std.math.isFinite(det)) return null;
        var r: Mat = .{ .a = m.d / det, .b = -m.b / det, .c = -m.c / det, .d = m.a / det };
        r.x = -(r.a * m.x + r.c * m.y);
        r.y = -(r.b * m.x + r.d * m.y);
        return r;
    }
    pub fn resting(m: Mat) bool {
        return @abs(m.a - 1) + @abs(m.b) + @abs(m.c) + @abs(m.d - 1) < 1e-9 and @abs(m.x) + @abs(m.y) < 1e-6;
    }
    pub fn map(m: Mat, x: f64, y: f64) Point {
        return .{ .x = m.a * x + m.c * y + m.x, .y = m.b * x + m.d * y + m.y };
    }
};
pub const Pose = struct {
    m: Mat = .{},
    px: f64 = 0,
    py: f64 = 0,
    opacity: f64 = 1,
    shown: bool = true,
    pub fn joint(p: Pose) Point {
        return p.m.map(p.px, p.py);
    }
};

pub fn f(x: anytype) f64 {
    return @floatFromInt(x);
}
pub fn u(x: anytype) usize {
    return @intCast(x);
}
pub fn text(c: C, v: V, key: ct.String) ct.String {
    return c.text(c.get(v, key)) orelse "";
}
pub fn eq(c: C, v: V, key: ct.String, s: ct.String) bool {
    return c.matches(v, key, std.mem.span(s));
}
pub fn parent(c: C, parts: V, i: usize) ?usize {
    return c.index(parts, c.get(c.at(parts, i), "parent"));
}
pub fn controlTime(t: f64, lag: f64, reverse: bool) f64 {
    return if (reverse) t + lag else t - lag;
}

fn random(n: u32, lane: u32) f64 {
    var h = (n *% 0x8da6b343) ^ (lane *% 0xd8163841);
    h = (h ^ (h >> 13)) *% 0x5bd1e995;
    h = (h ^ (h >> 15)) *% 0x2c1b3c6d;
    return f((h ^ (h >> 14)) >> 8) / 16777216;
}

// Measure an 80 ms Hann-weighted window centred at the content time.
// Map -42 dB to closed and -12 dB to fully open.
fn voice(c: C, source: u64, t: f64) ?f64 {
    const w: ct.audio.Window = .{ .first = @as(i64, @intFromFloat(@round(t * 48000))) - 1920, .frames = 3840, .rate = 48000 };
    const sound = c.read(source, w.request(c) orelse return null) orelse return null;
    const pcm = ct.audio.read(c, sound, w) orelse return null;
    var sum: f64 = 0;
    var weight: f64 = 0;
    for (0..w.frames) |i| {
        const k = 0.5 - 0.5 * @cos(std.math.tau * (f(i) + 0.5) / f(w.frames));
        var x: f64 = 0;
        for (pcm.samples.?[i * pcm.channels ..][0..pcm.channels]) |s| x += s;
        x /= f(pcm.channels);
        sum += k * x * x;
        weight += k;
    }
    const db = 10 * @log10(sum / weight + 1e-9);
    return std.math.clamp((db + 42) / 30, 0, 1);
}

pub fn control(c: C, row: V, t: f64) ?f64 {
    var value = ct.audio.curveValue(c, c.get(row, "keys"), "value", t, c.number(row, "value"));
    if (c.matches(row, "auto", "breathe")) {
        value += c.number(row, "depth") * @sin(std.math.tau * t / c.number(row, "every"));
    } else if (c.matches(row, "auto", "blink")) {
        var lane: u32 = 2166136261;
        for (std.mem.span(text(c, row, "$id"))) |ch| lane = (lane ^ ch) *% 16777619;
        const every = c.number(row, "every");
        const n = @floor(t / every);
        const seed: u32 = @truncate(@as(u64, @bitCast(@as(i64, @intFromFloat(n)))));
        const at = (n + 0.15 + 0.6 * random(seed, lane)) * every;
        const k = @max(0, 1 - @abs(t - at - 0.085) / 0.085);
        value += c.number(row, "depth") * @min(1, k * 1.6);
    } else if (c.matches(row, "auto", "sound")) {
        const source: u64 = @intFromFloat(c.number(row, "source"));
        if (source != 0) {
            const loud = voice(c, source, t) orelse {
                _ = c.fail("控制量读不到声音来源");
                return null;
            };
            value += c.number(row, "depth") * loud;
        }
    }
    return std.math.clamp(value, -2, 2);
}

const Mode = enum { draw, locate, style };
const Sample = struct { id: ct.String, t: f64, value: f64 };
const Controls = struct {
    c: C,
    trial: Trial,
    mode: Mode,
    samples: [64]?Sample = @splat(null),
    fn sample(s: *Controls, row: V, t: f64) ?f64 {
        const id = s.c.text(s.c.get(row, "$id")) orelse return null;
        if (s.trial.rest) return 0;
        if (s.trial.control) |key| if (ct.equal(id, std.mem.span(key))) return s.trial.value;
        for (&s.samples) |*slot| {
            if (slot.*) |v| {
                if (!ct.equal(id, std.mem.span(v.id))) continue;
                if (v.t == t) return v.value;
            }
            if (s.mode == .locate and s.c.matches(row, "auto", "sound") and s.c.number(row, "source") != 0) return null;
            const value = control(s.c, row, t) orelse return null;
            slot.* = .{ .id = id, .t = t, .value = value };
            return value;
        }
        _ = s.c.fail("控制量过多");
        return null;
    }
};

// Style queries omit motion. Position lookups cannot sample media, so a
// sound-driven transform may yield a time and a member but no point.
pub fn solve(c: C, v: V, parts: V, w: f64, h: f64, t: f64, trial: Trial, out: *Poses, wanted: ?*const [max]bool, mode: Mode) bool {
    const controls = c.get(v, "controls");
    const poses = c.get(v, "poses");
    const swaps = c.get(v, "swaps");
    const n = c.count(parts);
    if (n > max) {
        _ = c.fail("部件过多");
        return false;
    }
    var samples: Controls = .{ .c = c, .trial = trial, .mode = mode };
    var active: [max]bool = @splat(false);
    var local: [max]Mat = undefined;
    for (0..n) |i| {
        if (wanted != null and !wanted.?[i]) continue;
        var at: ?usize = i;
        while (at) |j| {
            if (active[j]) break;
            active[j] = true;
            if (mode == .style) break;
            at = parent(c, parts, j);
        }
    }
    for (0..n) |i| {
        if (!active[i]) continue;
        const part = c.at(parts, i);
        const key = text(c, part, "$id");
        const lag = c.number(part, "lag");
        var x: f64 = 0;
        var y: f64 = 0;
        var angle: f64 = 0;
        var sx: f64 = 1;
        var sy: f64 = 1;
        const p = &out[i];
        p.* = .{};
        if (mode != .style) {
            p.px = c.number(part, "px") * w;
            p.py = c.number(part, "py") * h;
        }
        for (0..c.count(poses)) |j| {
            const row = c.at(poses, j);
            if (!eq(c, row, "part", key)) continue;
            if (mode == .style and c.number(row, "opacity") == 1) continue;
            const driver = c.byKey(controls, text(c, row, "control")) orelse continue;
            if (mode == .locate and c.number(row, "x") == 0 and c.number(row, "y") == 0 and c.number(row, "angle") == 0 and c.number(row, "sx") == 1 and c.number(row, "sy") == 1) continue;
            var value = samples.sample(driver, controlTime(t, lag, false)) orelse return false;
            if (c.matches(row, "side", "plus")) value = @max(0, value);
            if (c.matches(row, "side", "minus")) value = @max(0, -value);
            p.opacity *= std.math.clamp(1 + (c.number(row, "opacity") - 1) * value, 0, 1);
            if (mode == .style) continue;
            x += c.number(row, "x") * value;
            y += c.number(row, "y") * value;
            angle += c.number(row, "angle") * value;
            sx *= @max(0, 1 + (c.number(row, "sx") - 1) * value);
            sy *= @max(0, 1 + (c.number(row, "sy") - 1) * value);
        }
        var listed = false;
        var here = false;
        if (mode != .locate) for (0..c.count(swaps)) |j| {
            const row = c.at(swaps, j);
            if (!eq(c, row, "part", key)) continue;
            const driver = c.byKey(controls, text(c, row, "control")) orelse continue;
            const value = samples.sample(driver, t) orelse return false;
            listed = true;
            if (value >= c.number(row, "from") and value < c.number(row, "to")) here = true;
        };
        p.shown = !listed or here;
        if (mode == .style) continue;
        const r = angle * std.math.pi / 180;
        const co = @cos(r);
        const si = @sin(r);
        var m: Mat = .{ .a = co * sx, .b = si * sx, .c = -si * sy, .d = co * sy };
        m.x = p.px + x * w - (m.a * p.px + m.c * p.py);
        m.y = p.py + y * h - (m.b * p.px + m.d * p.py);
        p.m = m;
        local[i] = m;
    }
    if (mode == .style) return true;
    for (0..n) |i| {
        if (!active[i]) continue;
        var up = parent(c, parts, i);
        var steps: usize = 0;
        while (up) |j| {
            if (steps >= n) return false;
            out[i].m = local[j].mul(out[i].m);
            up = parent(c, parts, j);
            steps += 1;
        }
    }
    return true;
}

pub fn keyed(c: C, v: V, id: ct.String, time: f64, value: f64) V {
    const original = c.byKey(c.get(v, "controls"), id) orelse return c.fail("请选择控制量");
    const controls = c.clone(c.get(v, "controls")) orelse return null;
    const next = c.clone(v) orelse return null;
    const updated = c.clone(original) orelse return null;
    const keys = c.get(updated, "keys");
    const list = c.array() orelse return null;
    const t = @round(time * 1000) / 1000;
    var i: usize = 0;
    while (i < c.count(keys) and c.number(c.at(keys, i), "t") < t) : (i += 1) c.append(list, c.at(keys, i));
    const existing = i < c.count(keys) and c.number(c.at(keys, i), "t") == t;
    const key = (if (existing) c.clone(c.at(keys, i)) else c.object()) orelse return null;
    if (!c.putNumber(key, "t", t) or !c.putNumber(key, "value", value)) return null;
    c.append(list, key);
    if (existing) i += 1;
    while (i < c.count(keys)) : (i += 1) c.append(list, c.at(keys, i));
    c.put(updated, "keys", list);
    c.setByKey(controls, id, updated);
    c.put(next, "controls", controls);
    return next;
}
