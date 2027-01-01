const ct = @import("cutrans");
const std = @import("std");
const side = 1536;
const count = 24 * 24;
const Site = struct { x: i32, y: i32 };
const Args = struct { call: ct.Call, seed: i32 };
const Result = struct { cell: u16, area: u32 };

// The Mac test harness compares these diagnostics with its own wall clock.
const Timeval = extern struct { sec: i64, usec: i32 };
extern fn gettimeofday(tv: *Timeval, tz: ?*anyopaque) c_int;
extern fn write(fd: c_int, data: [*]const u8, n: usize) isize;
fn trace(tag: []const u8, seed: i32) void {
    var tv: Timeval = undefined;
    if (gettimeofday(&tv, null) != 0) return;
    var buf: [100]u8 = undefined;
    const line = std.fmt.bufPrint(&buf, "ink.cells {s} {d} {d}\n", .{
        tag, seed, tv.sec * 1000000 + tv.usec,
    }) catch return;
    _ = write(2, line.ptr, line.len);
}

fn site(id: usize, seed: i32) Site {
    const i: i32 = @intCast(id);
    return .{
        .x = @mod(i, 24) * 64 + 12 + @mod(@mod(i * i * 151 + seed * 97, 4093), 41),
        .y = @divTrunc(i, 24) * 64 + 12 + @mod(@mod(i * 773 + seed * 103, 4087), 41),
    };
}

fn distance(p: Site, q: Site) i32 {
    const dx = p.x - q.x;
    const dy = p.y - q.y;
    return dx * dx + dy * dy;
}

// Visit every pixel exactly once. Ties go to the earlier printing cell.
fn raster(args: Args, ids: ?[]u16, areas: *[count]u32) !void {
    var sites: [count]Site = undefined;
    for (&sites, 0..) |*s, i| s.* = site(i, args.seed);
    @memset(areas, 0);
    for (0..side) |y| {
        if (args.call.cancelled()) return error.Cancelled;
        for (0..side) |x| {
            const id = nearest(&sites, .{ .x = @intCast(x), .y = @intCast(y) });
            if (ids) |pixels| pixels[y * side + x] = id;
            areas[id] += 1;
        }
    }
}

fn nearest(sites: *const [count]Site, p: Site) u16 {
    var best: i32 = std.math.maxInt(i32);
    var index: u16 = 0;
    for (sites, 0..) |s, i| {
        const d = distance(s, p);
        if (d < best) {
            best = d;
            index = @intCast(i);
        }
    }
    return index;
}

const Atlas = struct {
    ids: []u16,
    areas: [count]u32,

    pub fn init(memory: *ct.Memory, args: Args) !Atlas {
        trace("begin", args.seed);
        defer trace("end", args.seed);
        var atlas: Atlas = undefined;
        atlas.ids = try memory.allocator().alloc(u16, side * side);
        errdefer memory.allocator().free(atlas.ids);
        try raster(args, atlas.ids, &atlas.areas);
        return atlas;
    }

    pub fn deinit(self: *Atlas, memory: *ct.Memory) void {
        memory.allocator().free(self.ids);
    }
};

fn sample(args: Args, p: Site) ?Result {
    var status: ct.InstanceStatus = undefined;
    const pool = ct.Pool(Atlas, Args).borrow(args.call, .{
        .kind = "ink-voronoi/1",
        .key = std.mem.asBytes(&args.seed),
        .hint_bytes = @sizeOf(Atlas) + side * side * @sizeOf(u16),
        .status = &status,
    }, args) orelse {
        if (args.call.cancelled() or status != .budget) return null;
        // No retained table. Accumulate pixel counts on the stack for this query.
        var sites: [count]Site = undefined;
        for (&sites, 0..) |*s, i| s.* = site(i, args.seed);
        const id = nearest(&sites, p);
        var areas: [count]u32 = undefined;
        raster(args, null, &areas) catch return null;
        return .{ .cell = id, .area = areas[id] };
    };
    defer pool.release();
    const id = pool.item.ids[@intCast(p.y * side + p.x)];
    return .{ .cell = id, .area = pool.item.areas[id] };
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const seed: i32 = @intFromFloat(c.number(values, "seed"));
    const radius: i32 = @intFromFloat(c.number(values, "radius"));
    const p: Site = .{
        .x = @intFromFloat(c.number(c.request(), "x")),
        .y = @intFromFloat(c.number(c.request(), "y")),
    };
    const result = sample(.{ .call = c, .seed = seed }, p) orelse
        return if (c.cancelled()) null else c.fail("印花分区构造失败");
    const d = distance(p, site(result.cell, seed));
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "cell", @floatFromInt(result.cell))) return null;
    if (!c.putNumber(out, "area", @floatFromInt(result.area))) return null;
    if (!c.putNumber(out, "distance2", @floatFromInt(d))) return null;
    if (!c.putBool(out, "ink", d <= radius * radius)) return null;
    return out;
}
