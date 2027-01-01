//! A kept decoder reads forward. A fresh evaluation decodes one frame alone.
//! Both must show the same bytes, whatever order the times arrive in.
const std = @import("std");
const host = @import("session");
const j = host.j;

fn sample(s: *host.Session, a: j.A, space: j.S, id: j.V, t: f64, kept: bool) !u64 {
    var detail: ?j.S = null;
    if (!kept) s.warm.clear();
    var raw: host.media.Raw = .{};
    defer raw.deinit();
    const req = try j.obj(a, .{ .t = j.V{ .float = t }, .width = j.int(160), .height = j.int(90) });
    _ = s.raw(a, try j.obj(a, .{ .space = j.string(space), .id = id, .request = req }), &detail, &raw) catch |err| {
        std.debug.print("{s} at {d}\n", .{ detail orelse "", t });
        return err;
    };
    return std.hash.Wyhash.hash(0, raw.image.?.rgba);
}

pub fn main(init: std.process.Init) !void {
    const p = init.arena.allocator();
    var s = try host.Session.init(init.io, p, try host.paths.profile(init), try host.paths.runtime(init));
    defer s.deinit();
    var detail: ?j.S = null;
    const space = try j.str(try s.call(p, "open", try j.obj(p, .{ .environment = j.string("movies") }), &detail), "space");
    const comps = (try j.field(s.spaces.get(space).?.store.current(), "comps")).object;
    var prng = std.Random.DefaultPrng.init(32);
    const r = prng.random();
    for (comps.values()) |comp| {
        const id = try j.field(comp, "id");
        var times: std.ArrayList(f64) = .empty;
        for (0..40) |i| try times.append(p, 1.1 + @as(f64, @floatFromInt(i)) / 24);
        for (0..60) |i| try times.append(p, 0.4 + @as(f64, @floatFromInt(i)) / 60);
        for (0..12) |i| try times.appendSlice(p, &.{ 2 + @as(f64, @floatFromInt(i)) / 24, 2 + @as(f64, @floatFromInt(i + 1)) / 24 });
        for (0..30) |i| try times.append(p, 3.6 + @as(f64, @floatFromInt(i)) / 24); // across the end
        for (0..30) |i| try times.append(p, 3 - @as(f64, @floatFromInt(i)) / 30);
        for (0..30) |_| try times.append(p, r.float(f64) * 4.5);
        var walk: f64 = 0;
        for (0..60) |_| {
            walk += if (r.uintLessThan(u8, 6) == 0) r.float(f64) * 1.5 - 0.7 else r.float(f64) * 0.12;
            walk = std.math.clamp(walk, 0, 4.2);
            try times.append(p, walk);
        }
        const kept = try p.alloc(u64, times.items.len);
        var clock: [2]u64 = .{ 0, 0 };
        for ([_]bool{ true, false }, 0..) |mode, pass| {
            s.warm.clear();
            const begin = host.playback.now(init.io);
            for (times.items, kept) |t, *k| {
                var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
                defer arena.deinit();
                const h = try sample(&s, arena.allocator(), space, id, t, mode);
                if (mode) k.* = h else if (h != k.*) {
                    std.debug.print("{s}: a different picture at {d}\n", .{ try j.str(comp, "title"), t });
                    return error.PictureChanged;
                }
            }
            clock[pass] = (host.playback.now(init.io) - begin) / 1000 / times.items.len;
        }
        std.debug.print("{s}: {d} pictures identical, {d} us kept, {d} us alone\n", .{ try j.str(comp, "title"), kept.len, clock[0], clock[1] });
    }
}
