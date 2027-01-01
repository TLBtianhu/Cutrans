const ct = @import("cutrans");
extern fn lease_decode(raw: *ct.CT, a: u16, b: u16, ms: u32, broken: u32, out: *[2]f64) ct.InstanceStatus;

pub const Sample = struct { a: f64, b: f64, linear: [2]f64 };

pub fn sample(c: ct.Call, values: ct.Value) ?Sample {
    const api = c.linked("lease.srgb") orelse {
        _ = c.fail("未能连接灰阶表");
        return null;
    };
    const a = c.number(values, "a");
    const b = c.number(values, "b");
    const ms: u32 = @intFromFloat(c.number(c.request(), "holdMs"));
    const broken: u32 = @intFromBool(c.number(c.request(), "broken") != 0);
    var linear: [2]f64 = undefined;
    const status = lease_decode(api.raw, @intFromFloat(a), @intFromFloat(b), ms, broken, &linear);
    if (c.cancelled() or status == .cancelled) return null;
    if (status != .ok) {
        _ = c.fail(if (status == .failed) "灰阶表构造失败" else "灰阶表不可用");
        return null;
    }
    return .{ .a = a, .b = b, .linear = linear };
}

pub fn result(c: ct.Call, s: Sample, key: ct.String, value: f64) ct.Value {
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "a", s.a) or !c.putNumber(out, "b", s.b) or
        !c.putNumber(out, key, value)) return null;
    return out;
}

pub fn swatch(c: ct.Call, projection: ct.Value, center: f64) ct.Value {
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const out = c.buffer(w * h * 4) orelse return null;
    const levels = [3]u8{
        @intFromFloat(@round(c.number(projection, "a") / 257)),
        @intFromFloat(@round(center * 255)),
        @intFromFloat(@round(c.number(projection, "b") / 257)),
    };
    for (0..w) |x| {
        const g = levels[3 * x / w];
        out.bytes[4 * x ..][0..4].* = .{ g, g, g, 255 };
    }
    for (1..h) |y| @memcpy(out.bytes[w * 4 * y ..][0 .. w * 4], out.bytes[0 .. w * 4]);
    return out.value;
}
