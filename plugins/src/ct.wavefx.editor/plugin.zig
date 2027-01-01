const std = @import("std");
const ct = @import("cutrans");
const fx = @import("shared");
const V = ct.Value;

const Pixel = [4]u8;
fn pixel(rgb: u32) Pixel {
    return .{ @truncate(rgb >> 16), @truncate(rgb >> 8), @truncate(rgb), 255 };
}
const Signal = enum { wet, dry, difference };

fn sampleY(center: usize, radius: usize, sample: f32) usize {
    const position = @as(f64, @floatFromInt(center)) - @as(f64, @floatFromInt(radius)) * std.math.clamp(@as(f64, sample), -1, 1);
    return @intFromFloat(@round(position));
}

// Each lane covers ± full scale. Mark over-range columns without clipping
// audio. Include the preceding sample to connect transitions.
fn waveform(c: ct.Call, wet: []const f32, dry: []const f32, difference: ?[]const f32, channels: usize, signal: Signal) V {
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    if (h == 0 or w == 0 or w > std.math.maxInt(usize) / h / @sizeOf(Pixel)) return c.fail("波形尺寸超出范围");
    const image = c.buffer(w * h * @sizeOf(Pixel)) orelse return c.fail("无法分配波形图");
    const pixels: [*]Pixel = @ptrCast(image.bytes.ptr);
    const frames = wet.len / channels;
    const tracks = [_]?[]const f32{ wet, dry, difference };
    // Paint the selected signal last so identical samples retain its color.
    const order = [_]Signal{ if (signal == .wet) .dry else .wet, if (signal == .wet) .wet else .dry, .difference };
    const palette = ct.abi.ct_ink(c.raw);
    const ink = [_]Pixel{ pixel(palette.accent), pixel(palette.info), pixel(palette.selected) };
    const over = pixel(palette.@"error");
    const axis = pixel(palette.major);
    const background = [_]Pixel{ pixel(palette.background), pixel(palette.stripe) };
    for (0..channels) |ch| {
        const top = ch * h / channels;
        const end = (ch + 1) * h / channels;
        if (top == end) continue;
        const center = (top + end) / 2;
        const radius = (end - top - 1) / 2;
        for (top..end) |y| @memset(pixels[y * w ..][0..w], if (y == center) axis else background[ch % 2]);
        for (order) |trace| {
            const samples = tracks[@backingInt(trace)] orelse continue;
            for (0..w) |x| {
                var first = x * frames / w;
                const next = (x + 1) * frames / w;
                var low = samples[first * channels + ch];
                var high = low;
                if (first > 0 and (x - 1) * frames / w != first) first -= 1;
                for (first..next) |i| {
                    const sample = samples[i * channels + ch];
                    low = @min(low, sample);
                    high = @max(high, sample);
                }
                const color = if (low < -1 or high > 1) over else ink[@backingInt(trace)];
                const y0 = sampleY(center, radius, high);
                const y1 = sampleY(center, radius, low);
                for (y0..y1 + 1) |y| pixels[y * w + x] = color;
            }
        }
    }
    return image.value;
}

export fn ct_draw(raw: *ct.CT, v: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const mode = c.text(c.get(view, "monitor")) orelse return c.fail("缺少监听方式");
    const signal: Signal = if (ct.equal(mode, "dry")) .dry else if (ct.equal(mode, "difference")) .difference else .wet;
    var dry: []const f32 = undefined;
    var audio: V = fx.renderSignal(c, v, &dry) orelse return null;
    const target = fx.window(c) orelse return c.fail("音频采样率或窗口超出范围");
    const output = ct.audio.read(c, audio, target) orelse return c.fail("波形与音频长度不符");
    const wet = output.samples.?[0..dry.len];
    var difference: ?[]const f32 = null;
    if (signal != .wet) {
        const pcm = c.buffer(wet.len * @sizeOf(f32)) orelse return c.fail("无法分配监听音频");
        audio = c.clone(audio) orelse return c.fail("无法分配监听音频");
        if (signal == .dry) {
            @memcpy(pcm.bytes, std.mem.sliceAsBytes(dry));
        } else {
            const ptr: [*]f32 = @ptrCast(@alignCast(pcm.bytes.ptr));
            difference = ptr[0..wet.len];
            for (wet, dry, 0..) |after, before, i| {
                ptr[i] = after - before;
                if (!std.math.isFinite(ptr[i])) return c.fail("差值超出浮点采样范围");
            }
        }
        c.put(audio, "pcm", pcm.value);
    }
    if (c.matches(c.request(), "signal", "audio")) return audio;
    const image = waveform(c, wet, dry, difference, output.channels, signal) orelse return null;
    return ct.Signal.value(c, image, audio) orelse c.fail("无法分配试听结果");
}
