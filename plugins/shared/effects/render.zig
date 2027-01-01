//! Built-in stages and borrowed ct.processor resources share a single
//! chain. The dry monitor borrows the center of that same input window.
const std = @import("std");
const ct = @import("cutrans");
const a = ct.audio;
const V = ct.Value;

extern fn ct_wavefx_radius(rate: u32) u32;
extern fn ct_wavefx_kernel(half: [*]f64, rate: u32, low: f64, mid: f64, high: f64) void;
extern fn ct_wavefx_fir(input: [*]const f32, stride: u32, half: [*]const f64, radius: u32) f32;
extern fn ct_wavefx_width(pair: [*]f32, width: f64) void;

pub fn linear(db: f64) f64 {
    return @exp(db * 0.1151292546497022842);
}

pub fn window(c: ct.Call) ?a.Window {
    const w = a.window(c, c.request()) orelse return null;
    return if (w.rate <= 384000) w else null;
}

pub const Stage = struct {
    base: a.Processor,
    effect: union(enum) {
        level: f64,
        width: f64,
        clip: f64,
        eq: struct { low: f64, mid: f64, high: f64 },
    },

    pub fn init(rate: u32, effect: @FieldType(Stage, "effect")) Stage {
        const radius = if (effect == .eq) ct_wavefx_radius(rate) else 0;
        return .{ .base = .{ .rate = rate, .history = radius, .latency = radius, .process = run }, .effect = effect };
    }

    pub fn equalizer(c: ct.Call, v: V, rate: u32) Stage {
        const low = linear(c.number(v, "lowDb"));
        const mid = linear(c.number(v, "midDb"));
        const high = linear(c.number(v, "highDb"));
        if (low == mid and mid == high) return init(rate, .{ .level = low });
        return init(rate, .{ .eq = .{ .low = low, .mid = mid, .high = high } });
    }

    fn run(p: *const a.Processor, block: *const a.Block) callconv(.c) c_int {
        const stage: *const Stage = @alignCast(@fieldParentPtr("base", p));
        const input = block.input.samples orelse return 0;
        const channels = block.input.channels;
        const output = block.output[0 .. @as(usize, block.window.frames) * channels];
        switch (stage.effect) {
            .level => |gain| {
                for (output, 0..) |*sample, i| sample.* = @floatCast(input[i] * gain);
            },
            .width => |width| {
                @memcpy(output, input[0..output.len]);
                if (channels >= 2 and width != 1) {
                    for (0..block.window.frames) |i| ct_wavefx_width(output.ptr + i * channels, width);
                }
            },
            .clip => |cap| {
                for (output, 0..) |*sample, i| sample.* = @floatCast(std.math.clamp(@as(f64, input[i]), -cap, cap));
            },
            .eq => |bands| {
                var half: [1537]f64 = undefined; // 4 ms at 384 kHz, including the center tap.
                ct_wavefx_kernel(&half, p.rate, bands.low, bands.mid, bands.high);
                for (output, 0..) |*sample, i| sample.* = ct_wavefx_fir(input + i, channels, &half, p.history);
            },
        }
        return 1;
    }
};

fn readAudio(c: ct.Call, id: u64, w: a.Window) ?a.PCM {
    var buffer: [40]u8 = undefined;
    const key = std.fmt.bufPrintSentinel(&buffer, "in/{d}/{d}", .{ id, w.frames }, 0) catch return null;
    return a.recall(c, key, w, id, a.takeAudio);
}

pub fn stageError(c: ct.Call, index: usize, comptime message: []const u8) V {
    var buffer: [256]u8 = undefined;
    const text = std.fmt.bufPrintSentinel(&buffer, "第 {d} 级效果，" ++ message, .{index + 1}, 0) catch unreachable;
    return c.fail(text);
}

pub fn process(c: ct.Call, v: V, target: a.Window, slots: []a.Slot, sides: ?[]const u64, aligned: ?*[]const f32) V {
    const source: u64 = @intFromFloat(c.number(v, "source"));
    if (source == 0) return c.fail("请选择 ct.audio 输入");
    var windows: [16]a.Window = undefined;
    const extended = a.plan(slots, target, &windows) orelse return c.fail("请检查各级处理器的采样率、声道和采样窗口");
    const input = readAudio(c, source, extended) orelse return c.fail("请检查主输入的 PCM 长度、电平、声道数和时延");
    if (input.channels > 64) return c.fail("音频输入需有 1 至 64 个声道");
    if (sides) |ids| {
        for (slots, ids, 0..) |*slot, id, i| {
            if (slot.bypass != 0) continue;
            const p = slot.processor.?;
            if (p.channels != 0 and p.channels != input.channels) return stageError(c, i, "主输入声道数与处理器要求不符");
            if (id == 0) continue;
            slot.sidechain = readAudio(c, id, windows[i]) orelse return stageError(c, i, "请检查侧链的 PCM 长度、电平、声道数和时延");
            if (p.side_channels != 0 and p.side_channels != slot.sidechain.channels) return stageError(c, i, "侧链声道数与处理器要求不符");
        }
    }
    const result = a.chainAudio(c, slots, target, input) orelse return c.fail("请检查各级处理器的声道、侧链、时延和输出");
    if (aligned) |dry| {
        const start = @as(usize, @intCast(target.first - extended.first)) * input.channels;
        dry.* = input.samples.?[start..][0 .. @as(usize, target.frames) * input.channels];
    }
    return result;
}

pub fn renderSignal(c: ct.Call, v: V, aligned: ?*[]const f32) V {
    const target = window(c) orelse return c.fail("音频采样率或窗口超出范围");
    const eq = Stage.equalizer(c, v, target.rate);
    const width = Stage.init(target.rate, .{ .width = c.number(v, "width") });
    var slots = [_]ct.audio.Slot{ .{ .processor = &eq.base }, .{ .processor = &width.base } };
    return process(c, v, target, &slots, null, aligned);
}
