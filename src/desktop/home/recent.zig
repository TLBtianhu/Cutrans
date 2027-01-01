//! When each saved environment last changed. The names still come from the
//! session. This only adds what a person needs to find yesterday's work.
const std = @import("std");
const host = @import("session");
const j = host.j;
const S = j.S;
const heap = std.heap.c_allocator;

pub const Entry = struct { name: S, seconds: i64 };

const Clock = extern struct {
    sec: c_int = 0,
    min: c_int = 0,
    hour: c_int = 0,
    mday: c_int = 0,
    mon: c_int = 0,
    year: c_int = 0,
    wday: c_int = 0,
    yday: c_int = 0,
    isdst: c_int = 0,
    gmtoff: c_long = 0,
    zone: ?[*:0]const u8 = null,
};
extern "c" fn localtime_r(*const i64, *Clock) ?*Clock;

pub const Environments = struct {
    times: std.StringHashMapUnmanaged(i64) = .empty,
    arena: std.heap.ArenaAllocator = .init(heap),
    checked: u64 = 0,

    pub fn deinit(self: *Environments) void {
        self.arena.deinit();
        self.* = .{};
    }

    /// Newest first. File times are read again at most once a second, since
    /// the home page repaints for every pointer move.
    pub fn sorted(self: *Environments, a: j.A, session: *host.Session, names: []const j.V) ![]Entry {
        const now = host.playback.now(session.io);
        if (self.checked == 0 or now -| self.checked > 1_000_000_000 or self.times.count() != names.len) {
            _ = self.arena.reset(.retain_capacity);
            self.times = .empty;
            const own = self.arena.allocator();
            for (names) |name| {
                const path = try a.print("{s}/Environments/{s}/environment.json", .{ session.home, try j.text(name) });
                const info = std.Io.Dir.cwd().statFile(session.io, path, .{}) catch continue;
                try self.times.put(own, try own.dupe(u8, name.string), @intCast(@divFloor(info.mtime.nanoseconds, 1_000_000_000)));
            }
            self.checked = now;
        }
        const out = try a.alloc(Entry, names.len);
        for (out, names) |*entry, name| entry.* = .{ .name = name.string, .seconds = self.times.get(name.string) orelse 0 };
        std.mem.sort(Entry, out, {}, newer);
        return out;
    }

    fn newer(_: void, x: Entry, y: Entry) bool {
        return if (x.seconds != y.seconds) x.seconds > y.seconds else std.mem.lessThan(u8, x.name, y.name);
    }
};

pub fn when(a: j.A, io: std.Io, seconds: i64) S {
    if (seconds == 0) return "";
    const now: i64 = @intCast(@divFloor(std.Io.Timestamp.now(io, .real).toNanoseconds(), 1_000_000_000));
    var at = Clock{};
    var today = Clock{};
    if (localtime_r(&seconds, &at) == null or localtime_r(&now, &today) == null) return "";
    if (now >= seconds and now - seconds < 60) return "刚刚修改";
    const yesterday = now - 86400;
    var before = Clock{};
    if (localtime_r(&yesterday, &before) == null) return "";
    const h: u32 = @intCast(at.hour);
    const m: u32 = @intCast(at.min);
    const text = if (at.year == today.year and at.yday == today.yday)
        a.print("今天 {d}:{d:0>2} 修改", .{ h, m })
    else if (at.year == before.year and at.yday == before.yday)
        a.print("昨天 {d}:{d:0>2} 修改", .{ h, m })
    else if (at.year == today.year)
        a.print("{d} 月 {d} 日修改", .{ at.mon + 1, at.mday })
    else
        a.print("{d} 年 {d} 月 {d} 日修改", .{ at.year + 1900, at.mon + 1, at.mday });
    return text catch "";
}
