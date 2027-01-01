//! GPT-SoVITS V5 S2 + Generator on Apple Accelerate. Native F32 CPU
//! inference using only the official .pth files. One Engine per worker.
//! The semantic front end supplies the prompt, target tokens and phones.
const std = @import("std");
const weights_mod = @import("weights.zig");
const enc = @import("encoder.zig");
const flow = @import("flow.zig");
const Vocoder = @import("vocoder.zig").Vocoder;
const A = std.mem.Allocator;
const archive = @import("../semantic/archive.zig");
const S = []const u8;

const updates = @import("progress.zig");
pub const Progress = updates.Progress;

pub const Input = struct {
    prompt: []const i64,
    ref: []const i64,
    target: []const i64,
    tokens: []const i64,
    /// Channel-first, 704 FFT bins. No prompt-only silence padding.
    spec: []const f32,
    /// Channel-first, 100 normalized mel bands at 100 Hz.
    mel: []const f32,
    variant: S,
    seed: u32 = 42,
    progress: ?Progress = null,
    steps: u32,
    cfg: f64,
    speed: f64 = 1,

    fn ids(slice: []const i64, max_len: usize, vocab: i64) bool {
        if (slice.len == 0 or slice.len > max_len) return false;
        for (slice) |v| if (v < 0 or v >= vocab) return false;
        return true;
    }
    fn finite(x: []const f32, width: usize, max_frames: usize) bool {
        if (x.len == 0 or x.len % width != 0 or x.len > width * max_frames) return false;
        for (x) |v| if (!std.math.isFinite(v)) return false;
        return true;
    }
    fn validate(in: Input) !weights_mod.Model {
        if (!(in.speed >= 0.6 and in.speed <= 1.7) or !(in.cfg >= 0 and in.cfg <= 3) or in.seed > 2147483647) return error.InvalidField;
        switch (in.steps) {
            4, 8, 16, 32 => {},
            else => return error.InvalidField,
        }
        if (!ids(in.tokens, 1500, 1024)) return error.BadSpeechTrace;
        if (!ids(in.prompt, 512, 1024) or !ids(in.ref, 4096, 732) or !ids(in.target, 4096, 732)) return error.BadSpeechTensor;
        if (!finite(in.spec, 704, 512) or !finite(in.mel, 100, 1024)) return error.BadSpeechTensor;
        if (std.mem.eql(u8, in.variant, "turbo")) return .turbo;
        if (std.mem.eql(u8, in.variant, "dev")) return .dev;
        return error.InvalidField;
    }
};

pub const Engine = struct {
    adapter: ?*const @import("../lora.zig").Adapter = null,
    allocator: A,
    path: S,
    vocoder: ?Vocoder = null,
    model: ?weights_mod.Bank = null,

    /// Cached state uses the engine allocator. Workspaces, temporary file
    /// mappings and output use the job allocator supplied to generate().
    pub fn init(allocator: A, weights: S) !Engine {
        return .{ .allocator = allocator, .path = try allocator.dupe(u8, weights) };
    }
    pub fn deinit(self: *Engine) void {
        if (self.model) |*w| w.deinit();
        if (self.vocoder) |*v| v.deinit();
        self.allocator.free(self.path);
        self.* = undefined;
    }

    /// Caller owns the returned unnormalized 48 kHz mono PCM slice.
    pub fn generate(self: *Engine, job: *archive.Memory, in: Input) ![]f32 {
        const kind = try in.validate();
        const a = job.allocator();
        try updates.report(in.progress, "读取 V5 声学模型", 0, 1);
        if (self.vocoder == null) self.vocoder = try Vocoder.init(self.allocator, job, self.path);
        if (self.model) |*w| {
            if (w.kind != kind) {
                w.deinit();
                self.model = null;
            }
        }
        if (self.model == null) {
            var net = try weights_mod.Bank.init(self.allocator, job, self.path, kind);
            errdefer net.deinit();
            if (self.adapter) |weights| try weights.applyAcoustic(&net);
            self.model = net;
        }
        const w = &self.model.?;
        try updates.report(in.progress, "提取参考音色", 0, 2);
        const style = try enc.style(w, a, in.spec);
        const source = try enc.decode(w, a, in.prompt, in.ref, &style, 1);
        defer a.free(source);
        try updates.report(in.progress, "编码台词", 1, 2);
        const target = try enc.decode(w, a, in.tokens, in.target, &style, in.speed);
        defer a.free(target);
        const mel = try flow.synthesize(w, a, source, target, in.mel, .{ .seed = in.seed, .steps = in.steps, .cfg = @floatCast(in.cfg), .progress = in.progress });
        defer a.free(mel);
        const pcm = try a.alloc(f32, mel.len / 100 * 480);
        errdefer a.free(pcm);
        try self.vocoder.?.renderWithProgress(a, mel, pcm, in.progress);
        return pcm;
    }
};

test "拒绝无效语义、采样参数与非有限参考音" {
    const check = std.testing.expectError;
    const ids = &[_]i64{ 0, 1, 2 };
    const spec: [704]f32 = @splat(0.2);
    var mel: [100]f32 = @splat(0.1);
    var in = Input{ .variant = "turbo", .steps = 4, .cfg = 0, .ref = ids, .target = ids, .prompt = ids, .tokens = ids, .mel = &mel, .spec = &spec };
    try std.testing.expectEqual(weights_mod.Model.turbo, try in.validate());
    in.speed = 0.599;
    try check(error.InvalidField, in.validate());
    in.speed = 1.7;
    in.steps = 3;
    try check(error.InvalidField, in.validate());
    in.steps = 32;
    in.variant = "dev";
    in.cfg = 1.3;
    try std.testing.expectEqual(weights_mod.Model.dev, try in.validate());
    in.tokens = &.{1024};
    try check(error.BadSpeechTrace, in.validate());
    in.tokens = ids;
    in.ref = &.{732};
    try check(error.BadSpeechTensor, in.validate());
    in.ref = ids;
    mel[17] = std.math.nan(f32);
    try check(error.BadSpeechTensor, in.validate());
}

test "工作线程能在首次载入底模前取消" {
    const State = struct {
        count: u32 = 0,
        fn call(ptr: *anyopaque, _: []const u8, done: u32, total: u32) anyerror!void {
            const self: *@This() = @ptrCast(@alignCast(ptr));
            self.count += 1;
            try std.testing.expect(done == 0 and total == 1);
            return error.Cancelled;
        }
    };
    var state = State{};
    const t = std.testing;
    var engine = try Engine.init(t.allocator, "");
    defer engine.deinit();
    var job = archive.testMemory();
    try t.expectError(error.Cancelled, engine.generate(&job, .{
        .variant = "dev",
        .steps = 32,
        .cfg = 1.3,
        .ref = &.{0},
        .target = &.{0},
        .prompt = &.{0},
        .tokens = &.{0},
        .spec = &(@as([704]f32, @splat(0.1))),
        .mel = &(@as([100]f32, @splat(0.1))),
        .progress = .{ .ptr = &state, .notify = State.call },
    }));
    try t.expect(state.count == 1 and engine.model == null and engine.vocoder == null);
}

test {
    _ = @import("noise.zig");
}
