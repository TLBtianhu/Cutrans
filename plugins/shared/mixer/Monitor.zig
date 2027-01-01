//! Only keys survive in the view. Resolve them on every read against the
//! current immutable rows, including rows on other pages.
const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const Allocator = std.mem.Allocator;
const Keys = std.StringHashMapUnmanaged(void);
const Monitor = @This();

mute: Keys = .empty,
solo: Keys = .empty,
groups: Keys = .empty,
mask: []const u8 = &.{},

fn keys(c: ct.Call, arena: Allocator, rows: V, list: V) !Keys {
    var result: Keys = .empty;
    for (0..c.count(list)) |i| {
        const key = c.text(c.at(list, i)) orelse continue;
        if (c.byKey(rows, key) != null) try result.put(arena, std.mem.span(key), {});
    }
    return result;
}

pub fn init(c: ct.Call, arena: Allocator, values: V, settings: V) !Monitor {
    const tracks = c.get(values, "tracks");
    const groups = c.get(values, "groups");
    var m = Monitor{
        .mute = try keys(c, arena, tracks, c.get(settings, "mute")),
        .solo = try keys(c, arena, tracks, c.get(settings, "solo")),
        .groups = try keys(c, arena, groups, c.get(settings, "groups")),
    };
    // A removed track must not keep all surviving tracks silent.
    if (m.mute.count() == 0 and m.solo.count() == 0 and m.groups.count() == 0) return m;
    const n = c.count(tracks);
    const mask = try arena.alloc(u8, n + c.count(groups));
    for (mask[0..n], 0..) |*off, i| {
        const key = c.slice(c.get(c.at(tracks, i), "$id")) orelse return error.MissingKey;
        off.* = @intFromBool(m.mute.contains(key) or (m.solo.count() != 0 and !m.solo.contains(key)));
    }
    for (mask[n..], 0..) |*off, i| {
        const key = c.slice(c.get(c.at(groups, i), "$id")) orelse return error.MissingKey;
        off.* = @intFromBool(m.groups.contains(key));
    }
    m.mask = mask;
    return m;
}

// The reset button is visible only when a switch still has a live target.
pub fn canReset(c: ct.Call, values: V, settings: V) bool {
    inline for (.{ "mute", "solo", "groups" }) |field| {
        const rows = c.get(values, if (comptime std.mem.eql(u8, field, "groups")) "groups" else "tracks");
        const list = c.get(settings, field);
        for (0..c.count(list)) |i| {
            const key = c.text(c.at(list, i)) orelse continue;
            if (c.byKey(rows, key) != null) return true;
        }
    }
    return false;
}

pub fn toggle(c: ct.Call, settings: V, rows: V, index: usize, field: ct.String) V {
    const id = c.get(c.at(rows, index), "$id");
    const key = c.slice(id) orelse return c.fail("按下的混音轨已移除");
    const before = c.get(settings, field);
    const list = c.array() orelse return null;
    var found = false;
    var seen: Keys = .empty;
    defer seen.deinit(std.heap.c_allocator);
    for (0..c.count(before)) |i| {
        const item = c.at(before, i);
        const other = c.text(item) orelse continue;
        if (ct.equal(other, key)) {
            found = true;
        } else if (c.byKey(rows, other) != null) {
            const slot = seen.getOrPut(std.heap.c_allocator, std.mem.span(other)) catch return c.fail("无法更新监听开关");
            if (!slot.found_existing) c.append(list, item);
        }
    }
    if (!found) c.append(list, id);
    const next = c.clone(settings) orelse return null;
    c.put(next, field, list);
    return next;
}
