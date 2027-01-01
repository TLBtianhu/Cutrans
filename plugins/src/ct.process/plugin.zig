const std = @import("std");
const ct = @import("cutrans");
const motion = @import("motion.zig");
const V = ct.Value;

fn pixels(c: ct.Call, v: V, count: usize) ?[]const motion.Pixel {
    const bytes = c.data(v) orelse return null;
    if (bytes.len != count * @sizeOf(motion.Pixel)) return null;
    return @ptrCast(bytes);
}

fn readAt(c: ct.Call, source: u64, t: f64) V {
    const q = c.object() orelse return null;
    if (!ct.Signal.image.select(c, q) or !c.putNumber(q, "t", t)) return null;
    c.put(q, "width", c.get(c.request(), "width"));
    c.put(q, "height", c.get(c.request(), "height"));
    return c.read(source, q);
}

export fn ct_render(raw: *ct.CT, v: V) V {
    const c = ct.Call{ .raw = raw };
    const source: u64 = @intFromFloat(c.number(v, "source"));
    const signal = ct.Signal.parse(c, c.request()) orelse return c.fail("ct.process 取样内容无效");
    const strength: f32 = if (signal == .audio) 0 else @floatCast(c.number(v, "strength"));
    var fps: f64 = 0;
    var pos: f64 = 0;
    var full: V = null;
    if (strength != 0) {
        fps = c.number(v, "fps");
        pos = c.number(c.request(), "t") * fps;
        if (!std.math.isFinite(pos) or @abs(pos) > 1e12) return c.fail("ct.process 时间超限");
        // Only interpolation needs the full-frame displacement field.
        // Keep the original region for passthrough at source frame times.
        if (@abs(pos - @round(pos)) >= 1e-8) {
            full = c.clone(c.request()) orelse return null;
            c.put(full, "region", null);
        }
    }
    const now = c.read(source, full) orelse return c.fail("ct.process 无法读取音画来源");
    if (signal != .image) {
        const w = ct.audio.window(c, c.request()) orelse return c.fail("ct.process 来源需要匹配窗口的音频");
        _ = ct.audio.read(c, c.get(now, "audio"), w) orelse return c.fail("ct.process 来源需要匹配窗口的音频");
    }
    // Audio stays on the original clock. Never read masks or neighboring
    // images for an audio-only request, including at fractional picture times.
    if (full == null) return now;
    const width = c.number(c.request(), "width");
    const height = c.number(c.request(), "height");
    if (!(width >= 1 and height >= 1 and width <= 65536 and height <= 65536 and width * height <= 67108864))
        return c.fail("ct.process 图像尺寸超限");
    const grid = motion.Grid.init(@intFromFloat(width), @intFromFloat(height));
    const count: usize = @intCast(grid.w * grid.h);
    const original = pixels(c, c.get(now, "image"), count) orelse return c.fail("ct.process 来源需要同尺寸 RGBA 图像");
    const mask_id: u64 = @intFromFloat(c.number(v, "mask"));
    var mask: ?[]const motion.Pixel = null;
    var invert = false;
    if (mask_id != 0) {
        invert = c.number(v, "invert") != 0;
        const q = c.clone(full) orelse return c.fail("ct.process 无法创建遮罩请求");
        c.put(q, "signal", null);
        const matte = c.read(mask_id, q) orelse return c.fail("ct.process 无法读取遮罩");
        mask = pixels(c, matte, count) orelse return c.fail("ct.process 遮罩需要同尺寸 RGBA 图像");
    }
    const n = @floor(pos);
    const before = readAt(c, source, n / fps) orelse return c.fail("ct.process 读不到前一帧");
    const after = readAt(c, source, (n + 1) / fps) orelse return c.fail("ct.process 读不到后一帧");
    const left = pixels(c, c.get(before, "image"), count) orelse return c.fail("ct.process 邻帧尺寸错误");
    const right = pixels(c, c.get(after, "image"), count) orelse return c.fail("ct.process 邻帧尺寸错误");
    const matches = c.buffer(2 * grid.cells * @sizeOf(motion.Match)) orelse return c.fail("ct.process 无法分配运动场");
    const displacement = c.buffer(count * @sizeOf(motion.Warp)) orelse return c.fail("ct.process 无法分配位移图");
    const image = c.buffer(count * @sizeOf(motion.Pixel)) orelse return c.fail("ct.process 无法分配输出帧");
    grid.interpolate(original, left, right, @ptrCast(image.bytes), @ptrCast(@alignCast(matches.bytes)), @ptrCast(displacement.bytes), .{
        .fraction = @floatCast(pos - n),
        .strength = strength,
        .radius = @intFromFloat(c.number(v, "radius")),
        .threshold = @floatCast(c.number(v, "threshold")),
        .mask = mask,
        .invert = invert,
    });
    const result = c.clone(now) orelse return c.fail("ct.process 无法构建音画输出");
    c.put(result, "image", image.value);
    return result;
}
