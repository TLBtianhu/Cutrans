//! Gain and position are independent curves in one sorted list. The same
//! interpolation is used by the mixer and by the controls at the cursor.
const ct = @import("cutrans");
const a = ct.audio;
const V = ct.Value;
const S = ct.String;

pub const Position = [3]f64;
pub const Key = struct {
    pos: Position = @splat(0),
    db: f64 = 0,
    t: f64 = 0,
    ease: a.CurveEase = .linear,

    fn read(c: ct.Call, v: V) Key {
        var key = Key{ .pos = xyz(c, v), .db = c.number(v, "db"), .t = c.number(v, "t") };
        if (c.text(c.get(v, "ease"))) |name| {
            for ([_][]const u8{ "linear", "hold", "in", "out", "smooth", "smoother" }, 0..) |mode, i| {
                if (ct.equal(name, mode)) {
                    key.ease = @fromBackingInt(@intCast(i));
                    break;
                }
            }
        }
        return key;
    }

    fn interpolate(left: Key, right: Key, t: f64) Key {
        if (t >= right.t) return right;
        if (t <= left.t) return left;
        const u = a.curveSample(&.{ .{ .t = left.t, .value = 0, .ease = left.ease }, .{ .t = right.t, .value = 1 } }, t, 0);
        var result = Key{ .db = left.db + u * (right.db - left.db), .t = t };
        for (0..3) |i| result.pos[i] = left.pos[i] + u * (right.pos[i] - left.pos[i]);
        return result;
    }
};
pub fn xyz(c: ct.Call, v: V) Position {
    return .{ c.number(v, "x"), c.number(v, "y"), c.number(v, "z") };
}

extern fn ct_pan_speaker(channel: i32, channels: i32, out: [*]f64) i32;
pub fn speaker(c: ct.Call, layout: V, i: usize, n: usize) Position {
    if (c.count(layout) != 0) return xyz(c, c.at(layout, i));
    var p: Position = undefined;
    if (ct_pan_speaker(@intCast(i), @intCast(n), &p) == 0) return @splat(@import("std").math.nan(f64));
    return p;
}

fn controls(c: ct.Call, point: V, stage: bool) bool {
    return !c.matches(point, "target", if (stage) "增益" else "位置");
}

const Lane = struct {
    index: usize = 0,
    active: bool = false,
    left: Key = .{},
    right: Key = .{},

    fn sample(s: *Lane, c: ct.Call, keys: V, n: usize, t: f64, stage: bool) Key {
        while (s.index < n and (!s.active or t > s.right.t)) {
            const point = c.at(keys, s.index);
            s.index += 1;
            if (!controls(c, point, stage)) continue;
            s.left = s.right;
            s.right = Key.read(c, point);
            if (!s.active) {
                s.left = s.right;
                s.active = true;
            }
        }
        return if (s.active) s.left.interpolate(s.right, t) else s.right;
    }
};

// Sequential block reads traverse each lane once without retaining host values
// beyond the current call.
pub const Curve = struct {
    keys: V = null,
    n: usize = 0,
    group: bool = false,
    gain: Lane = .{},
    position: Lane = .{},

    pub fn init(c: ct.Call, row: V) Curve {
        const keys = c.get(row, "keys");
        const base = Key.read(c, row);
        return .{ .keys = keys, .n = c.count(keys), .group = c.get(row, "x") == null, .gain = .{ .right = base }, .position = .{ .right = base } };
    }
    pub fn sample(cv: *Curve, c: ct.Call, t: f64) Key {
        var result = cv.gain.sample(c, cv.keys, cv.n, t, false);
        if (!cv.group) result.pos = cv.position.sample(c, cv.keys, cv.n, t, true).pos;
        return result;
    }
};

fn setPosition(c: ct.Call, point: V, pos: Position) bool {
    return c.putNumber(point, "x", pos[0]) and c.putNumber(point, "y", pos[1]) and c.putNumber(point, "z", pos[2]);
}

// Random access for edits. Seek once, then look for a previous and a next
// active point on each lane separately, independent of the order of edits.
pub const Cursor = struct {
    keys: V,
    n: usize,
    at: usize,
    exists: bool,
    group: bool,
    db: f64,
    pos: Position,

    fn previous(cv: Cursor, c: ct.Call, stage: bool) V {
        var i = cv.at;
        while (i > 0) {
            i -= 1;
            const point = c.at(cv.keys, i);
            if (cv.group or controls(c, point, stage)) return point;
        }
        return null;
    }
    fn lane(cv: Cursor, c: ct.Call, t: f64, stage: bool) ?Key {
        const left = cv.previous(c, stage);
        for (cv.at..cv.n) |i| {
            const right = c.at(cv.keys, i);
            if (!controls(c, right, stage)) continue;
            const end = Key.read(c, right);
            return if (left == null or end.t == t) end else Key.read(c, left).interpolate(end, t);
        }
        return if (left != null) Key.read(c, left) else null;
    }
    pub fn init(c: ct.Call, row: V, t: f64) Cursor {
        const keys = c.get(row, "keys");
        var cv = Cursor{ .keys = keys, .n = c.count(keys), .at = 0, .exists = false, .group = c.get(row, "x") == null, .db = c.number(row, "db"), .pos = xyz(c, row) };
        var end = cv.n;
        while (cv.at < end) {
            const mid = (cv.at + end) / 2;
            if (c.number(c.at(keys, mid), "t") < t) cv.at = mid + 1 else end = mid;
        }
        cv.exists = cv.at < cv.n and c.number(c.at(keys, cv.at), "t") == t;
        if (cv.lane(c, t, false)) |k| cv.db = k.db;
        if (!cv.group) {
            if (cv.lane(c, t, true)) |k| cv.pos = k.pos;
        }
        return cv;
    }
    pub fn begin(cv: Cursor, c: ct.Call, stage: bool, gesture: V) bool {
        if (!c.putBool(gesture, "insert", cv.n != 0 and !cv.exists)) return false;
        if (!cv.group and cv.exists) {
            const point = c.at(cv.keys, cv.at);
            if (!controls(c, point, stage)) c.put(gesture, "original", point);
        }
        return true;
    }

    pub fn write(cv: Cursor, c: ct.Call, row: V, t: f64, axes: ?[2]S, x: f64, y: f64, reset: bool, gesture: V) bool {
        const stage = axes != null;
        const restore = if (reset) c.get(gesture, "original") else null;
        var point = row;
        if (cv.n != 0) {
            if (t < 0 or t > 86400000) return false;
            const keys = c.array() orelse return false;
            point = restore;
            if (restore == null and !(reset and c.number(gesture, "insert") != 0)) {
                point = (if (cv.exists) c.clone(c.at(cv.keys, cv.at)) else c.object()) orelse return false;
                if (!cv.exists) {
                    if (cv.previous(c, stage)) |p| c.put(point, "ease", c.get(p, "ease"));
                    if (!c.putNumber(point, "t", t) or !c.putNumber(point, "db", cv.db)) return false;
                    if (!cv.group and (!c.putText(point, "target", if (stage) "位置" else "增益") or !setPosition(c, point, cv.pos))) return false;
                } else if (!cv.group and !controls(c, point, stage)) {
                    if (!c.putText(point, "target", "全部")) return false;
                    // A previously inactive coordinate may be stale.
                    if (stage and !setPosition(c, point, cv.pos)) return false;
                }
            }
            for (0..cv.at) |i| c.append(keys, c.at(cv.keys, i));
            if (point != null) c.append(keys, point);
            for (cv.at + @as(usize, @intFromBool(cv.exists))..cv.n) |i| c.append(keys, c.at(cv.keys, i));
            c.put(row, "keys", keys);
        }
        if (point == null or restore != null) return true;
        if (axes) |pair| return c.putNumber(point, pair[0], x) and c.putNumber(point, pair[1], y);
        return c.putNumber(point, "db", x);
    }
};
