const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const a = ct.audio;

pub fn failure(c: ct.Call, row: V, message: ct.String) V {
    var buf: [256]u8 = undefined;
    const text = std.fmt.bufPrintSentinel(&buf, "音轨 @{s} · {s}", .{ c.slice(c.get(row, "$id")) orelse @as([]const u8, ""), std.mem.span(message) }, 0) catch return c.fail(message);
    return c.fail(text);
}

// Quantize the two absolute positions separately. Quantizing their difference
// can shift an onset by one frame even when the boundaries are sample accurate.
pub fn frame(seconds: f64, rate: f64) ?i64 {
    const start = @round(seconds * rate);
    return if (@abs(start) <= 0x1p51) @intFromFloat(start) else null;
}

pub fn sourceFrame(at: i64, origin: i64) i64 {
    return at - origin;
}

// The returned PCM already refers to its content time, regardless of latency.
pub fn trackAudio(c: ct.Call, row: V, w: a.Window) V {
    const output = c.buffer(a.size(w.frames, 2)) orelse return failure(c, row, "无法分配立体声缓冲");
    var latency: u32 = 0;
    if (c.number(row, "mute") == 0) audible: {
        const start = frame(c.number(row, "start"), @floatFromInt(w.rate)) orelse return failure(c, row, "起点超出取样范围");
        if (start >= w.first + w.frames) break :audible;
        const pad: u32 = @intCast(@max(start - w.first, 0));
        const local = a.Window{ .first = sourceFrame(w.first + pad, start), .frames = w.frames - pad, .rate = w.rate };
        const request = local.request(c) orelse return failure(c, row, "音源时间超出取样范围");
        const audio = c.read(@intFromFloat(c.number(row, "source")), request) orelse return failure(c, row, "读取音源失败");
        const src = a.read(c, audio, local) orelse return failure(c, row, "需要单声道或立体声 PCM");
        if (src.channels > 2) return failure(c, row, "需要单声道或立体声 PCM");
        const pan: f32 = @floatCast(c.number(row, "pan"));
        const left = 1 - @max(0, pan);
        const right = 1 + @min(0, pan);
        const mono = [_]f32{ left, right };
        const stereo = [_]f32{ left, 0, 0, right };
        const gain: f32 = @floatCast(std.math.pow(f64, 10, c.number(row, "db") / 20));
        if (@intFromPtr(output.bytes.ptr) % 4 != 0) return failure(c, row, "增益或声道转换超出有效范围");
        const dst: [*]f32 = @ptrCast(@alignCast(output.bytes.ptr));
        if (!a.mixAdd(dst + 2 * @as(usize, pad), 2, src.samples.?, src.channels, local.frames, gain, if (src.channels == 1) &mono else &stereo))
            return failure(c, row, "增益或声道转换超出有效范围");
        latency = src.latency;
    }
    return a.value(c, output.value, 2, latency) orelse failure(c, row, "无法交付立体声音频");
}

pub fn play(c: ct.Call, projection: V) V {
    const w = a.window(c, c.request()) orelse return c.fail("试听时间或长度无效");
    if (c.number(projection, "additive") == 0) return c.fail("独立编组不能直接相加，请用「提取单轨」选择一组");
    return a.multitrackMix(c, projection, w, 2) orelse c.fail("无法将分轨混合为立体声");
}
