//! Full-frame coordinates for ct.image, ct.video, ct.av and ct.layers.
//! A producer may return the full frame or the exact requested rectangle.
const std = @import("std");
const ct = @import("../Cutrans.zig");

pub const Region = extern struct {
    x: i32 = 0,
    y: i32 = 0,
    width: i32,
    height: i32,

    pub const ImageView = struct {
        /// Borrowed RGBA8 bytes beginning at the first requested pixel.
        /// Rows can include padding, so always advance by stride.
        pixels: []const u8,
        stride: usize,
    };

    /// Zero or absent extent reaches the corresponding edge. Reject malformed
    /// requests rather than silently changing what the consumer asked for.
    pub fn parse(c: ct.Call, request: ct.Value) ?Region {
        const area = c.get(request, "region");
        if (area != null and c.kind(area) != ct.abi.CT_OBJECT) return null;
        var n: [6]i32 = @splat(0);
        inline for (.{ "width", "height", "x", "y", "width", "height" }, 0..) |key, i| {
            const value = c.get(if (i < 2) request else area, key);
            if (value != null or i < 2) {
                if (c.kind(value) != ct.abi.CT_NUMBER) return null;
                const v = c.scalar(value);
                if (!(v >= 0 and v <= std.math.maxInt(i32)) or @trunc(v) != v) return null;
                n[i] = @intFromFloat(v);
            }
        }
        const w = n[0] - n[2];
        const h = n[1] - n[3];
        if (w <= 0 or h <= 0 or n[4] > w or n[5] > h) return null;
        return .{ .x = n[2], .y = n[3], .width = if (n[4] == 0) w else n[4], .height = if (n[5] == 0) h else n[5] };
    }

    pub fn rect(r: Region, c: ct.Call) ct.Value {
        const area = c.object() orelse return null;
        inline for (.{ "x", "y", "width", "height" }) |key| {
            if (!c.putNumber(area, key, @floatFromInt(@field(r, key)))) return null;
        }
        return area;
    }

    pub fn byteCount(r: Region) usize {
        return @as(usize, @intCast(r.width)) * @as(usize, @intCast(r.height)) * 4;
    }

    fn resolve(r: Region, c: ct.Call, request: ct.Value, image: ct.Value) ?ImageView {
        const bytes = c.data(image) orelse return null;
        if (bytes.len == r.byteCount()) return .{ .pixels = bytes, .stride = @as(usize, @intCast(r.width)) * 4 };
        // parse already bounded both dimensions by INT32_MAX. Their product
        // times four fits a 64-bit usize on every ABI 46 target.
        const w: usize = @intFromFloat(c.number(request, "width"));
        const h: usize = @intFromFloat(c.number(request, "height"));
        if (bytes.len != w * h * 4) return null;
        const start = 4 * (@as(usize, @intCast(r.y)) * w + @as(usize, @intCast(r.x)));
        return .{ .pixels = bytes[start..], .stride = w * 4 };
    }

    /// Use the request sent upstream, and only its image component.
    pub fn view(c: ct.Call, request: ct.Value, image: ct.Value) ?ImageView {
        const r = parse(c, request) orelse return null;
        return r.resolve(c, request, image);
    }

    pub fn crop(c: ct.Call, request: ct.Value, image: ct.Value) ct.Value {
        const r = parse(c, request) orelse return c.fail("区域或 RGBA 图像长度无效");
        const src = r.resolve(c, request, image) orelse return c.fail("区域或 RGBA 图像长度无效");
        const size = r.byteCount();
        if (size == (c.data(image) orelse return null).len) return image;
        const result = c.buffer(size) orelse return null;
        const row = @as(usize, @intCast(r.width)) * 4;
        for (0..@intCast(r.height)) |i| @memcpy(result.bytes[i * row ..][0..row], src.pixels[i * src.stride ..][0..row]);
        return result.value;
    }
};
