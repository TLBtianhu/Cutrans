//! 原生 GPT-SoVITS V5 参考特征与语义预测。引擎按工作线程串行复用。
//! 引擎保留权重、最近一段录音的特征，调用者持有本次返回的数组。
const std = @import("std");
const ar = @import("archive.zig");
const audio = @import("audio.zig");
const hubert = @import("hubert.zig");
const layers = @import("layers.zig");
const gpt = @import("gpt.zig");
const sample = @import("sample.zig");
const update = @import("../progress.zig");
pub const Progress = update.Progress;
const A = std.mem.Allocator;
const V = []const f32;
const Ids = []const i64;
const S = []const u8;

pub const Options = struct {
    seed: u32 = 42,
    top_k: u32 = 15,
    top_p: f32 = 1,
    temperature: f32 = 1,
    variant: S = "turbo",
    tokens: ?Ids = null,
    progress: ?Progress = null,

    fn model(self: Options) !ar.Model {
        if (std.mem.eql(u8, self.variant, "turbo")) return .turbo;
        if (std.mem.eql(u8, self.variant, "dev")) return .dev;
        return error.BadSpeechParameter;
    }
    fn sampling(self: Options) sample.Parameters {
        return .{ .seed = self.seed, .top_k = self.top_k, .top_p = self.top_p, .temperature = self.temperature };
    }
};

pub const Result = struct {
    // 这两个字段借用音素前端传入的数组。其余四个数组都属于本次调用。
    ref: Ids,
    target: Ids,
    prompt: Ids,
    tokens: Ids,
    spec: V,
    mel: V,

    pub fn deinit(self: *Result, a: A) void {
        a.free(self.tokens);
        a.free(self.mel);
        a.free(self.spec);
        a.free(self.prompt);
        self.* = undefined;
    }
};

const Recording = struct {
    variant: ar.Model,
    pcm: V,
    prompt: Ids,
    spec: V,
    mel: V,

    fn deinit(self: *Recording, a: A) void {
        a.free(self.mel);
        a.free(self.spec);
        a.free(self.prompt);
        a.free(self.pcm);
        self.* = undefined;
    }
};

fn checkPCM(pcm: V) !void {
    if (pcm.len < 3 * 48000 or pcm.len > 10 * 48000) return error.ReferenceDuration;
    var peak: f32 = 0;
    for (pcm) |v| {
        if (!std.math.isFinite(v)) return error.BadVoicePCM;
        peak = @max(peak, @abs(v));
    }
    if (peak <= 1e-5) return error.BadVoicePCM;
}

fn checkText(input: anytype) !void {
    if (input.phones.len == 0) return error.EmptySpeech;
    for (input.phones) |phone| if (phone < 0 or phone >= 732) return error.InvalidText;
    var cursor: usize = 0;
    for (input.segments) |seg| {
        if (seg.start != cursor or seg.len > input.phones.len - cursor) return error.InvalidText;
        cursor += seg.len;
        if (seg.language != .zh) continue;
        if (seg.tokens.len < 3 or seg.tokens.len > 512 or seg.tokens.len - 2 != seg.counts.len) return error.InvalidText;
        var left = seg.len;
        for (seg.counts) |n| {
            if (n < 0 or n > left) return error.InvalidText;
            left -= @intCast(n);
        }
        if (left != 0) return error.InvalidText;
        for (seg.tokens) |id| if (id < 0 or id >= 21128) return error.InvalidText;
    }
    if (cursor != input.phones.len) return error.InvalidText;
}

pub fn checkTokens(tokens: Ids) !void {
    if (tokens.len < 1 or tokens.len > 1500) return error.BadSpeechTrace;
    for (tokens) |id| if (id < 0 or id >= 1024) return error.BadSpeechTrace;
}

pub const Engine = struct {
    adapter: ?*const @import("../lora.zig").Adapter = null,
    memory: *ar.Memory,
    weights: S,
    speech: ?ar.Archive = null,
    bert: ?ar.Archive = null,
    model: ?gpt.Model = null,
    turbo: ?hubert.Quantizer = null,
    dev: ?hubert.Quantizer = null,
    previous: ?Recording = null,

    /// weights 指到 GPT_SoVITS/pretrained_models。各网络在首次使用时加载。
    pub fn init(memory: *ar.Memory, weights: S) !Engine {
        return .{ .memory = memory, .weights = try memory.allocator().dupe(u8, weights) };
    }

    /// Keep the generative network while returning optional reference data
    /// and lazily opened archives. Safe to repeat before any new inference.
    pub fn shrink(self: *Engine) void {
        if (self.previous) |*record| record.deinit(self.memory.allocator());
        if (self.turbo) |*q| q.deinit(self.memory.allocator());
        if (self.dev) |*q| q.deinit(self.memory.allocator());
        if (self.bert) |*net| net.close();
        if (self.speech) |*net| net.close();
        self.previous = null;
        self.turbo = null;
        self.dev = null;
        self.bert = null;
        self.speech = null;
    }

    pub fn deinit(self: *Engine) void {
        self.shrink();
        if (self.model) |*net| net.deinit(self.memory.allocator());
        self.memory.allocator().free(self.weights);
        self.* = undefined;
    }

    fn reference(self: *Engine, job: *ar.Memory, pcm: V, variant: ar.Model, progress: ?Progress) !*const Recording {
        // 用完整样本比对，文件同名而内容有修改时不会误用旧提示。
        if (self.previous) |*old| {
            if (old.variant == variant and std.mem.eql(f32, pcm, old.pcm)) return old;
        }
        const a = self.memory.allocator();
        const quant = if (variant == .turbo) &self.turbo else &self.dev;
        if (quant.* == null) quant.* = try hubert.Quantizer.init(a, job, self.weights, variant);
        if (self.speech == null) self.speech = try ar.Archive.open(self.memory, self.weights, .hubert);
        try update.report(progress, "分析参考录音", 1, 3);
        const ssl = try hubert.encode(job.allocator(), &self.speech.?, pcm);
        defer job.allocator().free(ssl);
        try update.report(progress, "分析参考录音", 2, 3);
        const prompt = try quant.*.?.extract(a, job.allocator(), ssl);
        errdefer a.free(prompt);
        const key = try a.dupe(f32, pcm);
        errdefer a.free(key);
        const feats = try audio.features(a, job.allocator(), pcm);
        if (self.previous) |*old| old.deinit(a);
        self.previous = .{ .variant = variant, .pcm = key, .prompt = prompt, .spec = feats.spec, .mel = feats.mel };
        return &self.previous.?;
    }

    fn languageFeatures(self: *Engine, scratch: A, input: anytype, out: []f32, progress: ?Progress, label: S) !void {
        @memset(out, 0);
        for (input.segments, 0..) |seg, i_segment| {
            try update.report(progress, label, i_segment, input.segments.len);
            // 非中文段用全零的 BERT 条件，音素编号仍会送到 GPT。
            if (seg.language != .zh) continue;
            if (self.bert == null) self.bert = try ar.Archive.open(self.memory, self.weights, .bert);
            const chars = try layers.bertChars(scratch, &self.bert.?, seg.tokens);
            defer scratch.free(chars);
            var dst = seg.start * 1024;
            // 跳过开头的 CLS 标记，按每字对应音素数重复行。
            for (seg.counts, 1..) |count, i| {
                for (0..@intCast(count)) |_| {
                    @memcpy(out[dst..][0..1024], chars[i * 1024 ..][0..1024]);
                    dst += 1024;
                }
            }
        }
    }

    fn predict(self: *Engine, job: *ar.Memory, ref: anytype, target: anytype, prompt: Ids, options: Options) !Ids {
        const a = job.allocator();
        if (options.tokens) |tokens| return a.dupe(i64, tokens);
        const phones = try std.mem.concat(a, i64, &.{ ref.phones, target.phones });
        defer a.free(phones);
        const bert = try a.alloc(f32, phones.len * 1024);
        defer a.free(bert);
        const split = ref.phones.len * 1024;
        try self.languageFeatures(a, ref, bert[0..split], options.progress, "编码逐字稿");
        try self.languageFeatures(a, target, bert[split..], options.progress, "编码台词");
        try update.report(options.progress, "准备语义模型", 0, 1);
        if (self.model == null) {
            var net = try gpt.Model.init(self.memory.allocator(), job, self.weights);
            errdefer net.deinit(self.memory.allocator());
            if (self.adapter) |weights| try weights.applySemantic(&net);
            self.model = net;
        }
        return self.model.?.generate(a, phones, bert, prompt, options.sampling(), options.progress);
    }

    /// pcm 是 48 kHz 单声道。ref 和 target 均为 gs_text 前端的 Result。
    pub fn infer(self: *Engine, job: *ar.Memory, pcm: V, ref: anytype, target: anytype, options: Options) !Result {
        const a = job.allocator();
        const variant = try options.model();
        if (options.tokens) |ids| try checkTokens(ids) else try options.sampling().check();
        try checkPCM(pcm);
        // 原版位置编码表覆盖 4000 个位置，限制意外输入的大矩阵开销。
        if (ref.phones.len > 4000 or target.phones.len > 4000 - ref.phones.len) return error.LineTooLong;
        try checkText(ref);
        try checkText(target);
        try update.report(options.progress, "分析参考录音", 0, 3);
        const record = try self.reference(job, pcm, variant, options.progress);
        try update.report(options.progress, "分析参考录音", 3, 3);
        const prompt = try a.dupe(i64, record.prompt);
        errdefer a.free(prompt);
        const spec = try a.dupe(f32, record.spec);
        errdefer a.free(spec);
        const mel = try a.dupe(f32, record.mel);
        errdefer a.free(mel);
        const tokens = try self.predict(job, ref, target, prompt, options);
        return .{ .ref = ref.phones, .target = target.phones, .prompt = prompt, .tokens = tokens, .spec = spec, .mel = mel };
    }
};

test "无效语义、静音和过短录音均在推理前拦截" {
    const expect = std.testing.expectError;
    try expect(error.BadSpeechTrace, checkTokens(&.{}));
    try expect(error.BadSpeechTrace, checkTokens(&.{ 0, 1024 }));
    try expect(error.BadSpeechTrace, checkTokens(&.{-1}));
    try checkTokens(&.{ 0, 1023 });
    try expect(error.ReferenceDuration, checkPCM(&.{0}));
    const silence = try std.testing.allocator.alloc(f32, 3 * 48000);
    defer std.testing.allocator.free(silence);
    @memset(silence, 0);
    try expect(error.BadVoicePCM, checkPCM(silence));
    silence[260] = std.math.nan(f32);
    try expect(error.BadVoicePCM, checkPCM(silence));
}

test {
    _ = audio;
    _ = sample;
}

test "非中文段保持零向量，校验混合文本的音素区间与中文分配" {
    const Segment = struct { language: enum { zh, ja, en }, start: usize, len: usize, tokens: Ids = &.{}, counts: Ids = &.{} };
    const mixed = [_]Segment{
        .{ .language = .ja, .start = 0, .len = 1 },
        .{ .language = .en, .start = 1, .len = 2 },
        .{ .language = .zh, .start = 3, .len = 2, .tokens = &.{ 101, 158, 102 }, .counts = &.{2} },
    };
    const Text = struct { phones: Ids, segments: []const Segment };
    try checkText(Text{ .phones = &.{ 12, 13, 14, 15, 16 }, .segments = &mixed });
    try std.testing.expectError(error.InvalidText, checkText(Text{ .phones = &.{ 12, 13, 14, 15 }, .segments = &mixed }));
    var invalid = mixed;
    invalid[2].counts = &.{3};
    try std.testing.expectError(error.InvalidText, checkText(Text{ .phones = &.{ 12, 13, 14, 15, 16 }, .segments = &invalid }));
    var memory = ar.testMemory();
    var engine = try Engine.init(&memory, "");
    defer engine.deinit();
    var output: [3 * 1024]f32 = @splat(1);
    try engine.languageFeatures(std.testing.allocator, Text{ .phones = &.{ 12, 13, 14 }, .segments = mixed[0..2] }, &output, null, "");
    try std.testing.expect(engine.bert == null);
    for (output) |v| try std.testing.expect(v == 0);
}

test "不支持的模型或采样参数直接拒绝" {
    try std.testing.expectError(error.BadSpeechParameter, (Options{ .variant = "v4" }).model());
    try std.testing.expectError(error.BadSpeechParameter, (Options{ .top_k = 0 }).sampling().check());
    try std.testing.expectError(error.BadSpeechParameter, (Options{ .top_p = std.math.nan(f32) }).sampling().check());
    try std.testing.expectError(error.BadSpeechParameter, (Options{ .temperature = 0 }).sampling().check());
}
