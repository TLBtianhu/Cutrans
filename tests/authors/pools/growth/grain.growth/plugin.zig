const std = @import("std");
const ct = @import("cutrans");
const os = @import("platform/threads.zig");
const lanes = 4;
const Allocator = std.mem.Allocator;
const Flag = std.atomic.Value(bool);

const Grain = struct {
    a: Allocator,
    rows: [lanes][]u8 = @splat(&.{}),

    pub fn init(m: *ct.Memory, _: void) !Grain {
        return .{ .a = m.allocator() };
    }

    pub fn deinit(self: *Grain, _: *ct.Memory) void {
        for (self.rows) |row| self.a.free(row);
    }
};

// The low bits form a periodic texture, independent of the requested extent.
fn sample(i: usize, lane: usize, seed: usize) u8 {
    return @truncate(i * (17 + 2 * lane) + ((i >> 3) ^ seed) * 13 + seed * 31 + lane * 7);
}

const Work = struct {
    retained: ?Allocator,
    old: []u8,
    scratch: Allocator,
    lane: usize,
    seed: usize,
    count: usize,
    span: usize,
    stop: *Flag,
    done: Flag = .init(false),
    candidate: ?[]u8 = null,
    energy: ?u64 = null,
    peak: u8 = 0,

    // Keep the last good prefix until every lane has grown successfully.
    fn run(w: *Work) !void {
        const n = w.count + w.span - 1;
        var raw = w.old;
        var temporary: ?[]u8 = null;
        defer if (temporary) |row| w.scratch.free(row);
        if (n > raw.len) {
            if (w.retained) |a| w.candidate = a.alloc(u8, n) catch null;
            if (w.candidate == null) temporary = try w.scratch.alloc(u8, n);
            raw = w.candidate orelse temporary.?;
            @memcpy(raw[0..w.old.len], w.old);
            for (w.old.len..n) |i| {
                if (i % 4096 == 0 and w.stop.load(.acquire)) return;
                raw[i] = sample(i, w.lane, w.seed);
            }
        }

        const filtered = try w.scratch.alloc(u8, w.count);
        defer w.scratch.free(filtered);
        for (filtered, 0..) |*out, i| {
            if (i % 512 == 0 and w.stop.load(.acquire)) return;
            var sum: u32 = 0;
            for (raw[i..][0..w.span]) |x| sum += x;
            out.* = @intCast(sum / w.span);
        }
        var total: u64 = 0;
        for (filtered, 0..) |v, i| {
            if (i % 4096 == 0 and w.stop.load(.acquire)) return;
            const contrast: u8 = @intCast(@abs(@as(i32, v) - 128));
            w.peak = @max(w.peak, contrast);
            total += @as(u64, contrast) * contrast;
        }
        w.energy = total;
    }

    fn launch(ptr: ?*anyopaque) callconv(.c) ?*anyopaque {
        const w: *Work = @ptrCast(@alignCast(ptr.?));
        defer w.done.store(true, .release);
        w.run() catch w.stop.store(true, .release);
        return null;
    }
};

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const seed: u8 = @intFromFloat(c.number(values, "seed"));
    const count: usize = @intFromFloat(c.number(c.request(), "count"));
    const span: usize = @intFromFloat(c.number(c.request(), "span"));
    const borrowed = ct.Pool(Grain, void).borrow(c, .{
        .kind = "four-rows/1",
        .key = std.mem.asBytes(&seed),
        .mode = .exclusive,
    }, {});
    defer if (borrowed) |lease| lease.release();
    if (c.cancelled()) return null;

    var stop: Flag = .init(false);
    var jobs: [lanes]Work = undefined;
    var threads: [lanes]os.Handle = undefined;
    var started: usize = 0;
    for (&jobs, 0..) |*w, i| {
        w.* = .{
            .retained = if (borrowed) |l| l.item.a else null,
            .old = if (borrowed) |l| l.item.rows[i] else &.{},
            .scratch = c.allocator(),
            .lane = i,
            .seed = seed,
            .count = count,
            .span = span,
            .stop = &stop,
        };
        if (os.pthread_create(&threads[i], null, Work.launch, w) != 0) {
            stop.store(true, .release);
            break;
        }
        started += 1;
    }

    // Only this thread can poll the host or access the lease.
    for (threads[0..started], 0..) |t, i| {
        while (!jobs[i].done.load(.acquire)) {
            if (c.cancelled()) stop.store(true, .release);
            _ = os.usleep(50);
        }
        if (os.pthread_join(t, null) != 0) unreachable;
    }
    var commit = !stop.load(.acquire) and !c.cancelled();
    for (jobs[0..started]) |w| commit = commit and w.candidate != null;
    if (borrowed) |l| {
        for (jobs[0..started], 0..) |w, i| {
            if (w.candidate) |row| {
                if (commit) l.item.rows[i] = row;
                l.item.a.free(if (commit) w.old else row);
            }
        }
    }
    if (c.cancelled()) return null;
    if (started != lanes) return c.fail("无法创建纹理计算线程");
    var energy: u64 = 0;
    var peak: u8 = 0;
    for (jobs) |w| {
        energy += w.energy orelse return c.fail("纹理计算未完成");
        peak = @max(peak, w.peak);
    }
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "energy", @floatFromInt(energy))) return null;
    if (!c.putNumber(out, "peak", @floatFromInt(peak))) return null;
    return out;
}
