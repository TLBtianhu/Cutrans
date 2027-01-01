//! Silero 16 kHz branch from the pinned mlx-community/silero-vad weights.
//! A State belongs to one utterance. We never retain audio between calls.
const std = @import("std");
const b = @import("files");
const resample = @import("resample.zig");
const A = std.mem.Allocator;
const F = []const f32;
pub const Segment = struct { sample: usize, end: usize };
pub const frame_samples = 1536;

const Loader = struct {
    /// The safetensors header, a flat JSON object with one entry per tensor.
    header: []const u8,
    data: F,

    fn numbers(text: []const u8, key: []const u8, out: []usize) ![]const usize {
        const at = (std.mem.find(u8, text, key) orelse return error.InvalidVadTensor) + key.len;
        const open = at + (std.mem.findScalar(u8, text[at..], '[') orelse return error.InvalidVadTensor) + 1;
        const end = open + (std.mem.findScalar(u8, text[open..], ']') orelse return error.InvalidVadTensor);
        var it = std.mem.splitScalar(u8, text[open..end], ',');
        var n: usize = 0;
        while (it.next()) |part| : (n += 1) {
            if (n == out.len) return error.InvalidVadTensor;
            out[n] = try std.fmt.parseInt(usize, std.mem.trim(u8, part, " "), 10);
        }
        return out[0..n];
    }

    fn get(self: Loader, comptime name: []const u8, shape: []const usize) !F {
        const at = std.mem.find(u8, self.header, "\"vad_16k." ++ name ++ "\"") orelse return error.VadTensorMissing;
        const end = at + (std.mem.findScalar(u8, self.header[at..], '}') orelse return error.InvalidVadTensor);
        const entry = self.header[at..end];
        var buf: [8]usize = undefined;
        if (std.mem.find(u8, entry, "\"F32\"") == null or !std.mem.eql(usize, try numbers(entry, "\"shape\"", &buf), shape)) return error.InvalidVadTensor;
        const range = try numbers(entry, "\"data_offsets\"", &buf);
        if (range.len != 2) return error.InvalidVadTensor;
        const first = range[0];
        const last = range[1];
        var bytes: usize = @sizeOf(f32);
        for (shape) |n| bytes *= n;
        if (first % 4 != 0 or last > self.data.len * 4 or first > last or last - first != bytes) return error.InvalidVadTensor;
        return self.data[first / 4 .. last / 4];
    }

    fn conv(self: Loader, comptime name: []const u8, in: usize, out: usize) !Conv {
        return .{ .weight = try self.get(name ++ ".weight", &.{ out, 3, in }), .bias = try self.get(name ++ ".bias", &.{out}) };
    }
};

const Conv = struct {
    weight: F,
    bias: F,

    // Time-major, one zero sample on each side. Consecutive rows share
    // input taps. Leading dimension is stride * channels.
    fn run(self: Conv, comptime steps: usize, comptime channels: usize, comptime stride: usize, comptime outputs: usize, input: F) [steps / stride * outputs]f32 {
        var padded: [(steps + 2) * channels]f32 = @splat(0);
        @memcpy(padded[channels..][0 .. steps * channels], input);
        var out: [steps / stride * outputs]f32 = undefined;
        product(&padded, self.weight, &out, steps / stride, outputs, 3 * channels, stride * channels);
        for (&out, 0..) |*v, i| v.* = @max(0, v.* + self.bias[i % outputs]);
        return out;
    }
};

const product = @import("platform/accelerate.zig").product;

fn sigmoid(x: f32) f32 {
    return 1 / (1 + @exp(-x));
}

const State = struct {
    hidden: [128]f32 = @splat(0),
    cell: [128]f32 = @splat(0),
    context: [64]f32 = @splat(0),
};

pub const Vad = struct {
    allocator: A,
    data: []f32,
    stft: F,
    layers: [4]Conv,
    wx: F,
    wh: F,
    bias: F,
    final: F,
    offset: f32,

    pub fn init(a: A, dir: []const u8) !Vad {
        var scratch = std.heap.ArenaAllocator.init(a);
        defer scratch.deinit();
        const tmp = scratch.allocator();
        const bytes = try b.file(tmp, b.path(tmp, dir, "silero-vad/model.safetensors"), 2179454);
        var digest: [32]u8 = undefined;
        std.crypto.hash.sha2.Sha256.hash(bytes, &digest, .{});
        if (!b.eq(&std.fmt.bytesToHex(digest, .lower), "185e0bc3ee2c48ce425a37209fe917a1aca22ab6b85799430dd1b4894087a8b8")) return error.InvalidVadModel;
        const base = 8 + std.mem.readInt(u64, bytes[0..8], .little);
        // The supplied tensor payload starts on an unaligned byte offset.
        const data = try a.alloc(f32, (bytes.len - base) / 4);
        errdefer a.free(data);
        @memcpy(std.mem.sliceAsBytes(data), bytes[base..]);
        const load = Loader{ .header = bytes[8..base], .data = data };
        return .{
            .allocator = a,
            .data = data,
            .stft = try load.get("stft_conv.weight", &.{ 258, 256, 1 }),
            .layers = .{
                try load.conv("conv1", 129, 128),
                try load.conv("conv2", 128, 64),
                try load.conv("conv3", 64, 64),
                try load.conv("conv4", 64, 128),
            },
            .wx = try load.get("lstm.Wx", &.{ 512, 128 }),
            .wh = try load.get("lstm.Wh", &.{ 512, 128 }),
            .bias = try load.get("lstm.bias", &.{512}),
            .final = try load.get("final_conv.weight", &.{ 1, 1, 128 }),
            .offset = (try load.get("final_conv.bias", &.{1}))[0],
        };
    }

    pub fn deinit(self: *Vad) void {
        self.allocator.free(self.data);
        self.* = undefined;
    }

    fn step(self: *const Vad, state: *State, pcm16: F) f32 {
        var window: [640]f32 = @splat(0);
        @memcpy(window[0..64], &state.context);
        @memcpy(window[64..][0..pcm16.len], pcm16);
        @memcpy(&state.context, window[512..576]);
        for (0..64) |i| window[576 + i] = window[574 - i];
        var spectrum: [4 * 258]f32 = undefined;
        product(&window, self.stft, &spectrum, 4, 258, 256, 128);
        var magnitudes: [4 * 129]f32 = undefined;
        for (&magnitudes, 0..) |*v, i| {
            const j = (i / 129) * 258 + i % 129;
            const re = spectrum[j];
            const im = spectrum[j + 129];
            v.* = @sqrt(re * re + im * im);
        }
        const c1 = self.layers[0].run(4, 129, 1, 128, &magnitudes);
        const c2 = self.layers[1].run(4, 128, 2, 64, &c1);
        const c3 = self.layers[2].run(2, 64, 2, 64, &c2);
        const c4 = self.layers[3].run(1, 64, 1, 128, &c3);
        var gates: [512]f32 = undefined;
        @memcpy(&gates, self.bias);
        const accumulate = @import("platform/accelerate.zig").accumulate;
        accumulate(self.wx, &c4, &gates);
        accumulate(self.wh, &state.hidden, &gates);
        var sum = self.offset;
        for (&state.hidden, &state.cell, 0..) |*h, *c, i| {
            c.* = sigmoid(gates[128 + i]) * c.* + sigmoid(gates[i]) * std.math.tanh(gates[256 + i]);
            h.* = sigmoid(gates[384 + i]) * std.math.tanh(c.*);
            sum += @max(0, h.*) * self.final[i];
        }
        return sigmoid(sum);
    }

    pub fn predict(self: *const Vad, a: A, pcm48mono: F) ![]const f32 {
        for (pcm48mono) |v| if (!std.math.isFinite(v)) return error.BadVoicePCM;
        const pcm = try a.alloc(f32, (pcm48mono.len + 2) / 3);
        defer a.free(pcm);
        resample.downsample(pcm48mono, pcm);
        const out = try a.alloc(f32, (pcm.len + 511) / 512);
        errdefer a.free(out);
        var state: State = .{};
        for (out, 0..) |*p, index| {
            p.* = self.step(&state, pcm[index * 512 .. @min(pcm.len, (index + 1) * 512)]);
            if (!std.math.isFinite(p.*)) return error.InvalidVadProbability;
        }
        return out;
    }

    pub fn detect(self: *const Vad, a: A, pcm48mono: F) ![]const Segment {
        const probs = try self.predict(a, pcm48mono);
        defer a.free(probs);
        return segments(a, probs, pcm48mono.len);
    }
};

fn emit(a: A, result: *std.ArrayList(Segment), first: usize, last: usize, duration: usize) !void {
    if (last - first < 250 * 48) return;
    const start = first -| 30 * 48;
    const end = @min(duration, last + 30 * 48);
    if (result.getLastOrNull()) |prev| {
        if (prev.end >= start) {
            result.items[result.items.len - 1].end = @max(prev.end, end);
            return;
        }
    }
    try result.append(a, .{ .sample = start, .end = end });
}

fn segments(a: A, probs: F, duration: usize) ![]const Segment {
    var result: std.ArrayList(Segment) = .empty;
    errdefer result.deinit(a);
    var onset: ?usize = null;
    var silence: ?usize = null;
    for (probs, 0..) |p, i| {
        const t = i * frame_samples;
        if (p >= 0.5) {
            onset = onset orelse t;
            silence = null;
        } else if (p < 0.35 and onset != null) {
            silence = silence orelse t;
            if (t - silence.? >= 100 * 48) {
                try emit(a, &result, onset.?, silence.?, duration);
                onset = null;
                silence = null;
            }
        }
    }
    if (onset) |start| try emit(a, &result, start, duration, duration);
    return result.toOwnedSlice(a);
}

test "VAD hysteresis with 100 ms silence, short blips and clipped padding" {
    const probs = [_]f32{ 0.65, 0.65, 0.65, 0.65, 0.65, 0.65, 0.65, 0.65, 0.43, 0.04, 0.04, 0.04, 0.04, 0.04, 0.9, 0.9, 0.9 };
    const list = try segments(std.testing.allocator, &probs, probs.len * frame_samples);
    defer std.testing.allocator.free(list);
    try std.testing.expectEqual(1, list.len);
    try std.testing.expectEqual(Segment{ .sample = 0, .end = 9 * frame_samples + 1440 }, list[0]);
}
