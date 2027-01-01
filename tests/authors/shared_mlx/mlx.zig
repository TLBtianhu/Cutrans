const ct = @import("cutrans");
const std = @import("std");

extern fn ct_mlx_borrow(call: *ct.CT) ?*anyopaque;
extern fn ct_mlx_release(call: *ct.CT, ticket: *anyopaque) void;
extern fn ct_mlx_dot_f32(ticket: *anyopaque, a: [*]const f32, b: [*]const f32, n: usize, result: *f32) c_int;
extern fn ct_mlx_memory(ticket: *anyopaque, active: *usize, cache: *usize) c_int;

const Usage = struct {
    active: usize = 0,
    cache: usize = 0,

    fn read(u: *Usage, ticket: *anyopaque) bool {
        return ct_mlx_memory(ticket, &u.active, &u.cache) == 1;
    }
};

// One lease covers the complete reduction. Never retain a native pointer.
pub fn measure(c: ct.Call, a: []const f32, b: []const f32, comptime normalize: fn (f64) f64) ct.Value {
    const request = c.request();
    const passes: usize = @intFromFloat(c.number(request, "passes"));
    const diagnostic = c.number(request, "probe") != 0;
    const device = c.linked("ct.mlx") orelse return c.fail("缺少 ct.mlx");
    const ticket = ct_mlx_borrow(device.raw) orelse return if (c.cancelled()) null else c.fail("无法借用 ct.mlx");
    defer ct_mlx_release(device.raw, ticket);

    var before: Usage = .{};
    if (diagnostic and !before.read(ticket)) return c.fail("读取初始用量失败");
    var sum: f64 = 0;
    for (0..passes) |_| {
        if (c.cancelled()) return null;
        var dot: f32 = 0;
        if (ct_mlx_dot_f32(ticket, a.ptr, b.ptr, a.len, &dot) != 1) return c.fail("点积失败");
        sum += dot;
    }
    const mean = sum / @as(f64, @floatFromInt(passes * a.len));
    if (diagnostic) {
        // Intentional failure after native work. Diagnostics never enter a cached projection.
        var after: Usage = .{};
        if (!after.read(ticket)) return c.fail("读取结束用量失败");
        var storage: [160]u8 = undefined;
        const message = std.fmt.bufPrint(storage[0..159], "mlx bytes {d} {d} -> {d} {d}", .{
            before.active, before.cache, after.active, after.cache,
        }) catch return c.fail("无法写诊断");
        storage[message.len] = 0;
        return c.fail(storage[0..message.len :0].ptr);
    }
    const out = c.object() orelse return null;
    return if (c.putNumber(out, "level", normalize(mean))) out else null;
}

pub fn meter(c: ct.Call, level: f64, color: [4]u8) ct.Value {
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const xstop: usize = @intFromFloat(@min(1, @max(0, level)) * @as(f64, @floatFromInt(w)));
    const canvas = c.buffer(w * h * 4) orelse return null;
    for (0..h) |y| {
        for (0..w) |x| {
            canvas.bytes[(y * w + x) * 4 ..][0..4].* =
                if (x < xstop) color else .{ 23, 32, 51, 255 };
        }
    }
    return canvas.value;
}
