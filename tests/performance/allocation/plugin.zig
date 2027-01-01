//! Measurement fixture. No projection cache, I/O or JSON work inside a sample.
const std = @import("std");
const ct = @import("cutrans");
const api = @import("storage");
const A = std.mem.Allocator;
const Tile = [64]u32;
const Page = [256]Tile;
const Tiles = [256]*Tile;
const Mode = enum { stack, many, slab, fixed, arena, instance };

fn now() u64 {
    var t: std.c.timespec = undefined;
    if (std.c.clock_gettime(.MONOTONIC_RAW, &t) != 0) unreachable;
    return @as(u64, @intCast(t.sec)) * std.time.ns_per_s + @as(u64, @intCast(t.nsec));
}

// Two passes over the same working set for every allocation strategy.
noinline fn energy(tiles: *const Tiles, seed: u32) u64 {
    for (tiles, 0..) |tile, i| {
        for (tile, 0..) |*v, j| v.* = seed + @as(u32, @intCast(i * tile.len + j));
    }
    var sum: u64 = 0;
    for (tiles) |tile| {
        for (tile) |v| sum += @as(u64, v) * v;
    }
    return sum;
}

fn contiguous(page: *Page, seed: u32) u64 {
    var tiles: Tiles = undefined;
    for (&tiles, page) |*slot, *tile| slot.* = tile;
    return energy(&tiles, seed);
}

// Arena and fixed storage are freed once as a whole by the caller.
fn small(a: A, seed: u32, comptime each: bool) ?u64 {
    var tiles: Tiles = undefined;
    var used: usize = 0;
    defer if (each) {
        for (tiles[0..used]) |tile| a.destroy(tile);
    };
    for (&tiles) |*slot| {
        slot.* = a.create(Tile) catch return null;
        used += 1;
    }
    return energy(&tiles, seed);
}

noinline fn stacked(seed: u32) u64 {
    var page: Page = undefined;
    return contiguous(&page, seed);
}

noinline fn run(c: ct.Call, mode: Mode, a: A, seed: u32) ?u64 {
    switch (mode) {
        .stack => return stacked(seed),
        .many => return small(a, seed, true),
        .slab, .fixed => {
            const page = a.create(Page) catch return null;
            defer a.destroy(page);
            if (mode == .slab) return contiguous(page, seed);
            var fixed = std.heap.FixedBufferAllocator.init(std.mem.asBytes(page));
            return small(fixed.allocator(), seed, false);
        },
        .arena => {
            var arena = std.heap.ArenaAllocator.init(a);
            defer arena.deinit();
            return small(arena.allocator(), seed, false);
        },
        .instance => {
            const lease = api.borrow(c, Page) orelse return null;
            defer lease.release();
            return contiguous(@ptrCast(@alignCast(lease.object)), seed);
        },
    }
}

// Only used by separate, untimed calls. Forward resize even when one backend
// refuses it so that the arena uses the same growth policy as in timed calls.
const Audit = struct {
    child: A,
    allocs: usize = 0,
    frees: usize = 0,
    acquired: usize = 0,
    released: usize = 0,
    resized: usize = 0,

    fn allocator(self: *Audit) A {
        return .{ .ptr = self, .vtable = &.{
            .alloc = allocate,
            .free = free,
            .resize = resize,
            .remap = A.noRemap,
        } };
    }
    fn allocate(ctx: *anyopaque, len: usize, alignment: std.mem.Alignment, ra: usize) ?[*]u8 {
        const self: *Audit = @ptrCast(@alignCast(ctx));
        const ptr = self.child.rawAlloc(len, alignment, ra) orelse return null;
        self.allocs += 1;
        self.acquired += len;
        return ptr;
    }
    fn free(ctx: *anyopaque, buf: []u8, alignment: std.mem.Alignment, ra: usize) void {
        const self: *Audit = @ptrCast(@alignCast(ctx));
        self.child.rawFree(buf, alignment, ra);
        self.frees += 1;
        self.released += buf.len;
    }
    fn resize(ctx: *anyopaque, buf: []u8, alignment: std.mem.Alignment, len: usize, ra: usize) bool {
        const self: *Audit = @ptrCast(@alignCast(ctx));
        if (!self.child.rawResize(buf, alignment, len, ra)) return false;
        self.resized += 1;
        if (len > buf.len) self.acquired += len - buf.len else self.released += buf.len - len;
        return true;
    }
};

// macOS rusage_info_v4, sampled while the entire working set is still alive.
// This path runs after timing. Keep the pointer table outside the interval.
extern "c" fn getpid() c_int;
extern "c" fn proc_pid_rusage(pid: c_int, flavor: c_int, buf: *[37]u64) c_int;

fn usage() ?[2]u64 {
    var fields: [37]u64 = undefined;
    if (proc_pid_rusage(getpid(), 4, &fields) != 0) return null;
    return .{ fields[8], fields[9] };
}

noinline fn footprint(c: ct.Call, mode: Mode, a: A) ct.Value {
    const n = 128;
    const items = std.heap.c_allocator.create([n]Tiles) catch return null;
    defer std.heap.c_allocator.destroy(items);
    @memset(std.mem.asBytes(items), 0);
    std.mem.doNotOptimizeAway(items);
    const before = usage() orelse return null;

    const page = if (mode == .slab) a.create([n]Page) catch return null else null;
    defer if (page) |p| a.destroy(p);
    var arena = std.heap.ArenaAllocator.init(a);
    defer arena.deinit();
    const child = if (mode == .arena) arena.allocator() else a;
    const all: *[n * 256]*Tile = @ptrCast(items);
    var used: usize = 0;
    defer if (mode == .many) {
        for (all[0..used]) |tile| a.destroy(tile);
    };
    for (all, 0..) |*slot, i| {
        slot.* = if (page) |p| &p[i / 256][i % 256] else child.create(Tile) catch return null;
        used += 1;
    }
    var sum: u64 = 0;
    for (items, 0..) |*tiles, i| sum += energy(tiles, @intCast(i + 1));
    const live = usage() orelse return null;
    const out = c.object() orelse return null;
    inline for (.{ "rss", "physical" }, 0..) |name, i| {
        c.put(out, name ++ "Before", c.num(@floatFromInt(before[i])));
        c.put(out, name ++ "Live", c.num(@floatFromInt(live[i])));
    }
    c.put(out, "energy", c.num(@floatFromInt(sum)));
    return out;
}

// Match the host allocator's resize behavior without changing the C heap.
const no_resize: A = .{
    .ptr = undefined,
    .vtable = &.{
        .alloc = std.heap.c_allocator.vtable.alloc,
        .free = std.heap.c_allocator.vtable.free,
        .resize = A.noResize,
        .remap = A.noRemap,
    },
};

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const name = c.text(c.get(input, "mode")) orelse return c.fail("需要分配方式");
    const mode = std.meta.stringToEnum(Mode, std.mem.span(name)) orelse return c.fail("未知分配方式");
    if (c.matches(input, "phase", "memory")) {
        if (mode != .many and mode != .arena and mode != .slab) return c.fail("不支持的测量方式");
        return footprint(c, mode, api.temporary(c));
    }
    const n = c.number(input, "count");
    const start = c.number(input, "seed");
    if (!(n >= 1 and n <= 128 and start >= 0 and start <= 500000)) return c.fail("输入超出测量范围");
    const count: usize = @intFromFloat(n);
    const seed: u32 = @intFromFloat(start);
    const upstream = if (c.matches(input, "backend", "libc"))
        std.heap.c_allocator
    else if (c.matches(input, "backend", "noResize"))
        no_resize
    else
        api.temporary(c);
    var audit = Audit{ .child = upstream };
    const inspect = c.matches(input, "phase", "audit");
    const a = if (inspect) audit.allocator() else upstream;
    var ns: [128]u64 = undefined;
    var sums: [128]u64 = undefined;
    for (0..count) |i| {
        const t = if (inspect) 0 else now();
        sums[i] = run(c, mode, a, seed + @as(u32, @intCast(i))) orelse return c.fail("分配或借用失败");
        ns[i] = if (inspect) 0 else now() - t;
    }
    const out = c.object() orelse return null;
    const times = c.array() orelse return null;
    const results = c.array() orelse return null;
    for (0..count) |i| {
        c.append(times, c.num(@floatFromInt(ns[i])) orelse return null);
        c.append(results, c.num(@floatFromInt(sums[i])) orelse return null);
    }
    c.put(out, "ns", times);
    c.put(out, "energy", results);
    if (inspect) {
        inline for (.{ "allocs", "frees", "acquired", "released", "resized" }) |key|
            c.put(out, key, c.num(@floatFromInt(@field(audit, key))) orelse return null);
    }
    return out;
}
