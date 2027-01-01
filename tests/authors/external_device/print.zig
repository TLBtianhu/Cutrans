const ct = @import("cutrans");
extern fn horizon_open(raw: *ct.CT, x: u32, token: *?*anyopaque) ?[*]const u8;
extern fn horizon_close(raw: *ct.CT, token: *anyopaque) void;
extern fn usleep(usec: u32) c_int;

pub fn render(raw: *ct.CT, values: ct.Value, comptime reflected: bool) ct.Value {
    const c = ct.Call{ .raw = raw };
    const req = c.request();
    const w: usize = @intFromFloat(c.number(req, "width"));
    const h: usize = @intFromFloat(c.number(req, "height"));
    const sun: u32 = @intFromFloat(c.number(values, "sun"));
    const provider = c.linked("horizon.quartz") orelse return c.fail("位图池未连接");
    var token: ?*anyopaque = null;
    defer if (token) |t| horizon_close(provider.raw, t);
    const src = horizon_open(provider.raw, sun, &token) orelse {
        if (c.cancelled()) return null;
        return c.fail("未取得 Quartz 位图");
    };
    const cols = c.allocator().alloc(u32, w) catch return c.fail("横向取样表分配失败");
    defer c.allocator().free(cols);
    // Preserve the sun's aspect ratio even in a narrow desktop viewport.
    const visible_w: usize = @max(1, @min(512, w * 256 / h));
    const visible_h: usize = @max(1, @min(256, h * 512 / w));
    for (cols, 0..) |*p, i| {
        const x = (512 - visible_w) / 2 + (2 * i + 1) * visible_w / (2 * w);
        p.* = @intCast(if (reflected) 511 - x else x);
    }
    const out = c.buffer(w * h * 4) orelse return null;
    // Reproducible inspection window for overlapping requests, disabled by default.
    var left: u32 = @intFromFloat(c.number(req, "probeMs"));
    while (left != 0) {
        if (c.cancelled()) return null;
        const ms: u32 = @min(left, 10);
        _ = usleep(ms * 1000);
        left -= ms;
    }
    for (0..h) |y| {
        if (c.cancelled()) return null;
        const row = (256 - visible_h) / 2 + (2 * y + 1) * visible_h / (2 * h);
        const offset = row * 512;
        for (cols, 0..) |x, i| {
            out.bytes[(y * w + i) * 4 ..][0..4].* = src[(offset + x) * 4 ..][0..4].*;
        }
    }
    return out.value;
}
