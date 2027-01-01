//! A stateless chain evaluator for ct.processor. A processor may keep an
//! internal cache but must be callable at any position, in any order.
const std = @import("std");
const ct = @import("../Cutrans.zig");
const a = @import("root.zig");
const Window = a.Window;
const PCM = a.PCM;
const max_count = std.math.maxInt(i32);
pub const side_none = 0;
pub const side_optional = 1;
pub const side_required = 2;

pub const Block = extern struct {
    input: PCM,
    sidechain: PCM = .{},
    window: Window,
    output: [*]f32,
};

pub const Processor = extern struct {
    abi: u32 = ct.abi_version,
    size: u32 = @sizeOf(Processor),
    rate: u32 = 0,
    channels: u32 = 0,
    history: u32 = 0,
    latency: u32 = 0,
    sidechain: u32 = side_none,
    side_channels: u32 = 0,
    process: ?*const fn (*const Processor, *const Block) callconv(.c) c_int = null,

    pub fn valid(p: *const Processor) bool {
        return p.abi == ct.abi_version and p.size == @sizeOf(Processor) and
            p.rate > 0 and p.rate <= max_count and p.channels <= max_count and
            @as(u64, p.history) + p.latency < max_count and p.sidechain <= side_required and
            p.side_channels <= max_count and (p.sidechain != side_none or p.side_channels == 0) and p.process != null;
    }

    fn outputWindow(p: *const Processor, w: Window) Window {
        return .{ .first = w.first + p.history, .frames = w.frames - (p.history + p.latency), .rate = w.rate };
    }
};

pub const Slot = extern struct {
    processor: ?*const Processor = null,
    bypass: c_int = 0,
    sidechain: PCM = .{},
};

/// Ownership passes to the host only on success.
pub fn publish(c: ct.Call, p: *Processor, cost: usize, release: ct.Call.ResourceCallback) ct.Value {
    if (!p.valid() or cost < @sizeOf(Processor)) return null;
    return c.resource("ct.processor", p, cost, release, null);
}

pub fn handle(c: ct.Call, resource: ct.Value) ?*const Processor {
    if (c.kind(resource) != ct.abi.CT_RESOURCE) return null;
    const raw = c.handle(resource, "ct.processor") orelse return null;
    if (@intFromPtr(raw) % @alignOf(Processor) != 0) return null;
    const p: *const Processor = @ptrCast(@alignCast(raw));
    return if (p.valid()) p else null;
}

pub fn processorRead(c: ct.Call, id: u64) ?*const Processor {
    return if (id == 0) null else handle(c, c.read(id, null));
}

/// Work backwards. A sidechain pays only for its own stage and the stages
/// after it. Bypassed entries get zero frames.
pub fn plan(slots: []const Slot, target: Window, stages: ?[]Window) ?Window {
    if (!target.valid() or (stages != null and stages.?.len < slots.len)) return null;
    var w = target;
    var channels: u32 = 0;
    var i = slots.len;
    while (i > 0) {
        i -= 1;
        if (slots[i].bypass != 0) {
            if (stages) |out| out[i] = .{};
            continue;
        }
        const p = slots[i].processor orelse return null;
        if (!p.valid() or p.rate != w.rate or (channels != 0 and p.channels != 0 and channels != p.channels)) return null;
        w = w.expand(p.history, p.latency) orelse return null;
        if (p.channels != 0) channels = p.channels;
        if (stages) |out| out[i] = w;
    }
    return w;
}

extern "c" fn malloc(usize) ?*anyopaque;
extern "c" fn free(?*anyopaque) void;

/// Return the compensated latency in frames. Discard the destination on
/// failure. At most two temporary windows are needed, whatever the depth.
pub fn process(slots: []const Slot, target: Window, input: PCM, result: []f32) ?u32 {
    var w = plan(slots, target, null) orelse return null;
    const bytes = a.size(target.frames, input.channels);
    if (bytes == 0 or result.len != bytes / @sizeOf(f32) or !input.matches(w) or
        !a.disjoint(result.ptr, bytes, input.samples.?, a.size(w.frames, input.channels))) return null;
    var lag = input.latency;
    var active: usize = 0;
    for (slots) |slot| {
        if (slot.bypass != 0) continue;
        active += 1;
        const p = slot.processor.?;
        if (p.channels != 0 and p.channels != input.channels) return null;
        const side = slot.sidechain;
        if (side.samples) |samples| {
            if (p.sidechain == side_none or (p.side_channels != 0 and p.side_channels != side.channels) or
                !side.matches(w) or !a.disjoint(result.ptr, bytes, samples, a.size(w.frames, side.channels))) return null;
            lag = @max(lag, side.latency);
        } else if (p.sidechain == side_required) return null;
        lag = std.math.add(u32, lag, p.latency) catch return null;
        w = p.outputWindow(w);
    }
    if (active == 0) {
        @memcpy(result, input.samples.?[0..result.len]);
        return input.latency;
    }
    var work: [2]?[*]f32 = .{ null, null };
    defer for (work) |tmp| if (tmp) |ptr| free(ptr);
    var current = input;
    for (slots) |slot| {
        if (slot.bypass != 0) continue;
        active -= 1;
        const p = slot.processor.?;
        w = p.outputWindow(current.window);
        const n = a.size(w.frames, current.channels);
        // Subsequent windows can only shrink.
        const out = if (active == 0) result else blk: {
            const tmp = &work[active % 2];
            if (tmp.* == null) tmp.* = @ptrCast(@alignCast(malloc(n) orelse return null));
            break :blk tmp.*.?[0 .. n / @sizeOf(f32)];
        };
        // An incomplete callback must never leak uninitialized audio.
        @memset(out, std.math.nan(f32));
        const block = Block{ .input = current, .sidechain = slot.sidechain, .window = w, .output = out.ptr };
        if (p.process.?(p, &block) != 1 or !a.finite(out)) return null;
        if (slot.sidechain.samples != null) current.latency = @max(current.latency, slot.sidechain.latency);
        current.latency += p.latency;
        current.window = w;
        current.samples = out.ptr;
    }
    return lag;
}

pub fn chainAudio(c: ct.Call, slots: []const Slot, target: Window, input: PCM) ct.Value {
    const bytes = a.size(target.frames, input.channels);
    if (bytes == 0 or !target.valid()) return null;
    const result = c.buffer(bytes) orelse return null;
    if (@intFromPtr(result.bytes.ptr) % @alignOf(f32) != 0) return null;
    const dst: [*]f32 = @ptrCast(@alignCast(result.bytes.ptr));
    const lag = process(slots, target, input, dst[0 .. bytes / @sizeOf(f32)]) orelse return null;
    return a.value(c, result.value, input.channels, lag);
}

test "stage windows, side input latency, bypass, incomplete output and overlap" {
    const Fixture = struct {
        fn copy(p: *const Processor, b: *const Block) callconv(.c) c_int {
            for (0..b.window.frames) |i| b.output[i] = b.input.samples.?[i + p.history];
            return 1;
        }
        fn incomplete(_: *const Processor, _: *const Block) callconv(.c) c_int {
            return 1;
        }
    };
    const target = Window{ .first = 100, .frames = 10, .rate = 48000 };
    const first = Processor{ .rate = 48000, .history = 8, .latency = 3, .process = Fixture.copy };
    var last = Processor{ .rate = 48000, .history = 2, .latency = 1, .sidechain = side_required, .process = Fixture.copy };
    var slots = [_]Slot{ .{ .processor = &first }, .{ .bypass = 1 }, .{ .processor = &last } };
    var stages: [3]Window = undefined;
    const expanded = plan(&slots, target, &stages).?;
    try std.testing.expectEqual(Window{ .first = 90, .frames = 24, .rate = 48000 }, expanded);
    try std.testing.expectEqual(expanded, stages[0]);
    try std.testing.expectEqual(0, stages[1].frames);
    try std.testing.expectEqual(Window{ .first = 98, .frames = 13, .rate = 48000 }, stages[2]);
    var samples: [24]f32 = undefined;
    for (&samples, 0..) |*v, i| v.* = @floatFromInt(i + 90);
    const input = PCM{ .samples = &samples, .window = expanded, .channels = 1, .latency = 5 };
    var result: [10]f32 = undefined;
    try std.testing.expect(process(&slots, target, input, &result) == null);
    slots[2].sidechain = .{ .samples = &samples, .window = stages[2], .channels = 1, .latency = 15 };
    try std.testing.expectEqual(16, process(&slots, target, input, &result).?);
    try std.testing.expectEqualSlices(f32, samples[10..20], &result);
    try std.testing.expect(process(&slots, target, input, samples[10..20]) == null);
    last.process = Fixture.incomplete;
    try std.testing.expect(process(&slots, target, input, &result) == null);
}
