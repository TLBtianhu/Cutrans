//! ct.layers integer compositing and isolated blend modes. Inputs use straight
//! RGBA. Clipping always consumes the previous layer's own effective alpha.
const std = @import("std");
const ct = @import("cutrans");
const Blend = ct.Layers.Blend;
const Style = ct.Layers.Style;

export fn ct_layers_blend(name: ?ct.String, out: ?*Blend) c_int {
    const s = name orelse return 0;
    const ptr = out orelse return 0;
    ptr.* = std.meta.stringToEnum(Blend, std.mem.span(s)) orelse return 0;
    return 1;
}

export fn ct_layers_over(dst: *[4]u8, src: *const [3]u8, alpha: u8) void {
    if (alpha == 0) return;
    const a: u32 = alpha;
    const d = dst[3] * (255 - a);
    const total = 255 * a + d;
    inline for (0..3) |k| dst[k] = @intCast((src[k] * (255 * a) + dst[k] * d + total / 2) / total);
    dst[3] = @intCast((total + 127) / 255);
}

fn component(mode: Blend, b: f64, s: f64) f64 {
    return switch (mode) {
        .multiply => b * s,
        .screen => b + s - b * s,
        .overlay => if (b <= 0.5) 2 * b * s else 1 - 2 * (1 - b) * (1 - s),
        .darken => @min(b, s),
        .lighten => @max(b, s),
        .difference => @abs(b - s),
        .exclusion => b + s - 2 * b * s,
        .add => @min(1, b + s),
        .subtract => @max(0, b - s),
        .hardLight => if (s <= 0.5) 2 * b * s else 1 - 2 * (1 - b) * (1 - s),
        .softLight => if (s <= 0.5) b - (1 - 2 * s) * b * (1 - b) else b + (2 * s - 1) * ((if (b <= 0.25) ((16 * b - 12) * b + 4) * b else @sqrt(b)) - b),
        else => s,
    };
}

fn f(x: anytype) f64 {
    return @floatFromInt(x);
}

fn blendPixel(dst: *[4]u8, src: *const [3]u8, a: u32, mode: Blend) void {
    const b: u32 = dst[3];
    const d = b * (255 - a);
    const total = 255 * a + d;
    inline for (0..3) |k| {
        const mixed = 255 * component(mode, f(dst[k]) / 255, f(src[k]) / 255);
        dst[k] = @intFromFloat((f(src[k] * a * (255 - b)) + mixed * f(a) * f(b) + f(dst[k] * d)) / f(total) + 0.5);
    }
    dst[3] = @intCast((total + 127) / 255);
}

export fn ct_layers_merge(dst: ?[*]u8, previous: ?[*]u8, pixels: ?[*]const u8, mask: ?[*]const u8, count: usize, style: Style) c_int {
    if ((dst == null and style.dependency == 0) or count > std.math.maxInt(usize) / 4 or
        !(style.opacity >= 0 and style.opacity <= 1) or @backingInt(style.blend) > @backingInt(Blend.softLight)) return 0;
    const prev = (previous orelse return 0)[0..count];
    if (style.visible == 0 or pixels == null or style.opacity == 0) {
        @memset(prev, 0);
        return 1;
    }
    for (prev, 0..) |*alpha, i| {
        const src = pixels.?[4 * i ..][0..4];
        var a = f(src[3]) * style.opacity;
        if (mask) |m| a *= f(m[i]) / 255;
        if (style.clip != 0) a *= f(alpha.*) / 255;
        alpha.* = @intFromFloat(a + 0.5);
        if (style.dependency != 0 or alpha.* == 0) continue;
        const d = dst.?[4 * i ..][0..4];
        if (style.blend == .normal or d[3] == 0) ct_layers_over(d, src[0..3], alpha.*) else blendPixel(d, src[0..3], alpha.*, style.blend);
    }
    return 1;
}

export fn ct_layers_crop8(source: ?[*]const u8, width: c_int, height: c_int, channels: c_int, r: ct.Region, destination: ?[*]u8) c_int {
    const src = source orelse return 0;
    const dst = destination orelse return 0;
    if (width <= 0 or height <= 0 or (channels != 1 and channels != 4) or
        r.x < 0 or r.y < 0 or r.width <= 0 or r.height <= 0 or
        r.width > width - r.x or r.height > height - r.y) return 0;
    const ch: usize = @intCast(channels);
    const stride = @as(usize, @intCast(width)) * ch;
    const len = @as(usize, @intCast(r.width)) * ch;
    for (0..@intCast(r.height)) |i| {
        const at = (@as(usize, @intCast(r.y)) + i) * stride + @as(usize, @intCast(r.x)) * ch;
        @memmove(dst[i * len ..][0..len], src[at..][0..len]);
    }
    return 1;
}
