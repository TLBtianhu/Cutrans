const std = @import("std");
const ct = @import("cutrans");
const Field = @import("field.zig").Field;

const Cached = struct {
    field: Field,

    pub fn init(m: *ct.Memory, seed: u32) !Cached {
        return .{ .field = try Field.init(m.allocator(), seed) };
    }

    pub fn deinit(self: *Cached, m: *ct.Memory) void {
        self.field.deinit(m.allocator());
    }
};

const Pool = ct.Pool(Cached, u32);
fn borrow(c: ct.Call, seed: u32) ?Pool {
    return Pool.borrow(c, .{ .kind = "periodic-map/1", .key = std.mem.asBytes(&seed) }, seed);
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const seed: u32 = @intFromFloat(c.number(values, "seed"));
    const x: u8 = @intFromFloat(c.number(values, "x"));
    const y: u8 = @intFromFloat(c.number(values, "y"));
    const cached = borrow(c, seed);
    defer if (cached) |lease| lease.release();
    if (c.cancelled()) return null;
    const field = if (cached) |lease| lease.item.field else Field.init(c.allocator(), seed) catch return c.fail("扩散场临时内存不足");
    defer if (cached == null) field.deinit(c.allocator());
    const out = c.object() orelse return null;
    return if (c.putNumber(out, "sum", @floatFromInt(field.sample(x, y)))) out else null;
}

// Diagnostic service only. Keep wall clock measurements out of the projection.
extern fn clock_gettime_nsec_np(clock_id: c_uint) u64;
fn now() u64 {
    return clock_gettime_nsec_np(4);
}

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const n = c.number(input, "seed");
    if (!(n >= 0 and n <= 4294967295 and @floor(n) == n)) return c.fail("种子超出范围");
    const seed: u32 = @intFromFloat(n);
    const sites = [_][2]u8{ .{ 0, 0 }, .{ 113, 201 }, .{ 255, 35 }, .{ 137, 128 } };
    const before = now();
    const cached = borrow(c, seed) orelse return c.fail("测量需要保留实例");
    defer cached.release();
    const field = cached.item.field;
    const first = field.sample(0, 0);
    const acquire_ns = now() - before;
    var total: u64 = 0;
    const hot = now();
    for (0..1024) |j| {
        const site = sites[j % sites.len];
        total += field.sample(site[0], site[1]);
    }
    const batch_ns = now() - hot;
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "acquireNs", @floatFromInt(acquire_ns)) or
        !c.putNumber(out, "batchNs", @floatFromInt(batch_ns)) or
        !c.putNumber(out, "first", @floatFromInt(first)) or
        !c.putNumber(out, "total", @floatFromInt(total))) return null;
    return out;
}
