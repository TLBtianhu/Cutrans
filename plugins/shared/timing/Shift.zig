//! A selection is a consecutive run in the order that was actually read.
//! Capture only keys and timing. Keep words, flags and text on their rows.
const std = @import("std");
const ct = @import("cutrans");
pub const Grid = @import("Grid.zig");
const Call = ct.Call;
const V = ct.Value;

pub const Range = struct {
    first: usize,
    last: usize,

    pub fn from(c: Call, rows: V, choice: V) ?Range {
        const first = c.index(rows, c.get(choice, "cue")) orelse return null;
        const last = if (c.matches(choice, "through", "")) first else c.index(rows, c.get(choice, "through")) orelse return null;
        return if (last >= first) .{ .first = first, .last = last } else null;
    }

    pub fn contains(self: Range, i: usize) bool {
        return self.first <= i and i <= self.last;
    }

    pub fn snapshot(self: Range, c: Call, rows: V) V {
        const items = c.array() orelse return null;
        for (self.first..self.last + 1) |i| {
            const row = c.at(rows, i);
            const item = c.object() orelse return null;
            inline for (.{ "$id", "start", "end" }) |key| c.put(item, key, c.get(row, key));
            c.append(items, item);
        }
        return items;
    }
};

pub const Input = enum { action, drag, release };
pub const Goal = union(enum) { delta: f64, start: f64, end: f64 };

/// Proposals are addressed by the original cue, not by position or text.
/// Use the old rows so this works even when a merge removes a cue.
pub fn retire(c: Call, v: V, next: V, first: usize, after: usize) bool {
    const proposals = c.get(v, "suggestions");
    if (c.count(proposals) == 0) return true;
    const cues = c.get(v, "cues");
    const heap = std.heap.c_allocator;
    var touched: std.StringHashMapUnmanaged(void) = .empty;
    defer touched.deinit(heap);
    for (first..after) |i| {
        const key = c.slice(c.get(c.at(cues, i), "$id")) orelse return false;
        touched.put(heap, key, {}) catch return false;
    }
    const kept = c.array() orelse return false;
    for (0..c.count(proposals)) |i| {
        const row = c.at(proposals, i);
        if (!touched.contains(c.slice(c.get(row, "cue")) orelse return false)) c.append(kept, row);
    }
    if (c.count(kept) != c.count(proposals)) c.put(next, "suggestions", kept);
    return true;
}

pub fn apply(c: Call, v: V, before: V, goal: Goal, input: Input) V {
    const rows = c.get(v, "cues");
    const n = c.count(before);
    const count = c.count(rows);
    const first = c.index(rows, c.get(c.at(before, 0), "$id")) orelse return c.fail("所选首句已不存在");
    const after = first + n;
    if (after > count) return c.fail("所选段落已改变，请重新选择");

    const start = c.number(c.at(before, 0), "start");
    const end = c.number(c.at(before, n - 1), "end");
    const left = if (first == 0) 0 else c.number(c.at(rows, first - 1), "end");
    const right = if (after == count) 360000 else c.number(c.at(rows, after), "start");
    const requested = switch (goal) {
        .start => |t| t - start,
        .end => |t| t - end,
        .delta => |d| d,
    };
    const lo = left - start;
    const hi = right - end;
    const epsilon = 1e-10;
    if (input == .action) {
        if (requested < lo - epsilon) return c.fail(if (first == 0) "平移后首句早于 0 秒" else "平移后首句会与前一句重叠");
        if (requested > hi + epsilon) return c.fail(if (after == count) "平移后末句超过 360000 秒" else "平移后末句会与下一句重叠");
    }
    const delta = std.math.clamp(requested, lo, hi);
    if (delta == 0 and c.number(c.at(rows, first), "start") == start) return c.clone(v);
    // Preserve the requested anchor exactly. At contact use the neighbour's
    // actual number so that later linked trims see one shared boundary.
    const anchor = if (goal == .end) end else start;
    const destination = if (requested != delta) anchor + delta else switch (goal) {
        .start, .end => |t| t,
        .delta => anchor + delta,
    };
    const lines = c.clone(rows) orelse return null;
    for (0..n) |k| {
        const item = c.at(before, k);
        const row = c.at(rows, first + k);
        if (!c.matches(row, "$id", c.slice(c.get(item, "$id")) orelse return null))
            return c.fail("所选段落已改变，请重新选择");
        const update = c.clone(row) orelse return null;
        inline for (.{ "start", "end" }) |key| {
            const old = c.number(item, key);
            const t = if (delta == 0) old else if (old == start and delta < 0 and delta - lo <= epsilon)
                left
            else if (old == end and delta > 0 and hi - delta <= epsilon)
                right
            else if (old == anchor or destination < anchor / 2)
                destination + (old - anchor)
            else
                old + delta;
            if (!c.putNumber(update, key, std.math.clamp(t, left, right))) return null;
        }
        c.set(lines, first + k, update);
    }
    const next = c.clone(v) orelse return null;
    c.put(next, "cues", lines);
    if (input != .drag and delta != 0 and !retire(c, v, next, first, after)) return null;
    return next;
}

pub fn action(c: Call, v: V, args: V, target: enum { relative, seconds, beat }) V {
    const rows = c.get(v, "cues");
    const range = Range.from(c, rows, args) orelse return c.fail("请选择首句，末句不得排在首句之前");
    const before = range.snapshot(c, rows) orelse return null;
    const goal: Goal = switch (target) {
        .relative => .{ .delta = c.number(args, "delta") },
        .seconds => .{ .start = c.number(args, "at") },
        .beat => blk: {
            const time = Grid.fromView(c, args).at(c.number(args, "bar"), c.number(args, "beat")) orelse
                return c.fail("小节内的拍位超出每小节拍数");
            break :blk if (c.matches(args, "snapPoint", "end")) .{ .end = time } else .{ .start = time };
        },
    };
    return apply(c, v, before, goal, .action);
}
