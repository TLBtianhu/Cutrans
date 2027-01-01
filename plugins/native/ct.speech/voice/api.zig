//! Speak a line in the voice of a short recording. C interface.
const std = @import("std");
const Frontend = @import("text/root.zig").Frontend;
const semantic = @import("semantic/root.zig");
const acoustic = @import("acoustic/root.zig");
const Memory = @import("cutrans").Memory;

const Notify = *const fn (?*anyopaque, f64, [*:0]const u8) callconv(.c) c_int;
const Adapter = @import("lora.zig").Adapter;
const Engine = struct {
    memory: *Memory,
    adapter: ?*Adapter,
    lock: std.atomic.Mutex = .unlocked,
    text: Frontend,
    semantic: semantic.Engine,
    acoustic: acoustic.Engine,
};
const Watch = struct {
    call: ?Notify,
    user: ?*anyopaque,
    from: f64,
    to: f64,
    fn step(raw: *anyopaque, label: []const u8, done: u32, total: u32) anyerror!void {
        const w: *Watch = @ptrCast(@alignCast(raw));
        const call = w.call orelse return;
        var buf: [256]u8 = undefined;
        const message = std.fmt.bufPrintSentinel(&buf, "{s}", .{label}, 0) catch "正在配音";
        const part = @as(f64, @floatFromInt(done)) / @as(f64, @floatFromInt(@max(total, 1)));
        if (call(w.user, w.from + (w.to - w.from) * part, message.ptr) == 0) return error.Cancelled;
    }
};

export fn ct_voice_abi() u32 {
    return 4;
}

/// `dir` holds Frontend and Models. Nothing large is read until it is needed.
export fn ct_voice_open(dir: [*:0]const u8, tune: ?[*:0]const u8, memory: *Memory, exhausted: *bool) ?*anyopaque {
    return open(std.mem.span(dir), tune, memory) catch |err| {
        exhausted.* = err == error.OutOfMemory;
        return null;
    };
}
fn open(dir: []const u8, tune: ?[*:0]const u8, memory: *Memory) !*Engine {
    const heap = memory.allocator();
    const adapter = if (tune) |path| try Adapter.load(memory, path) else null;
    errdefer if (adapter) |t| t.unload();
    const e = try heap.create(Engine);
    errdefer heap.destroy(e);
    const words = try std.fs.path.join(heap, &.{ dir, "Frontend" });
    defer heap.free(words);
    const weights = try std.fs.path.join(heap, &.{ dir, "Models/GSV5/GPT_SoVITS/pretrained_models" });
    defer heap.free(weights);
    var text = try Frontend.init(heap, words);
    errdefer text.deinit();
    var meaning = try semantic.Engine.init(memory, weights);
    errdefer meaning.deinit();
    e.* = .{ .memory = memory, .adapter = adapter, .text = text, .semantic = meaning, .acoustic = try acoustic.Engine.init(heap, weights) };
    e.semantic.adapter = adapter;
    e.acoustic.adapter = adapter;
    return e;
}
/// Only the owner of an idle, exclusive engine may ask to release caches.
export fn ct_voice_shrink(raw: *anyopaque) void {
    const e: *Engine = @ptrCast(@alignCast(raw));
    e.semantic.shrink();
    e.text.shrink();
}

export fn ct_voice_close(raw: ?*anyopaque) void {
    const e: *Engine = @ptrCast(@alignCast(raw orelse return));
    e.acoustic.deinit();
    e.semantic.deinit();
    e.text.deinit();
    if (e.adapter) |t| t.unload();
    e.memory.allocator().destroy(e);
}

const Request = extern struct {
    /// 3 to 10 seconds, mono, 48 kHz, and exactly what is said in it.
    voice: [*]const f32,
    frames: usize,
    said: [*:0]const u8,
    said_language: [*:0]const u8,
    text: [*:0]const u8,
    language: [*:0]const u8,
    speed: f64,
    seed: u32,
    /// 0 is quick, 1 takes longer and follows the recording more closely.
    fine: u32,
    notify: ?Notify,
    user: ?*anyopaque,
};

/// 0 success, 1 cancelled, 2 recording must be 3 to 10 s, 3 text not usable,
/// 4 too long, 5 model files missing, 6 other, 7 allocation denied.
/// Output and workspaces use the job's memory, never the retained engine.
export fn ct_voice_speak(raw: *anyopaque, job: *Memory, q: *const Request, out: *?[*]f32, count: *usize) c_int {
    const e: *Engine = @ptrCast(@alignCast(raw));
    while (!e.lock.tryLock()) std.atomic.spinLoopHint();
    defer e.lock.unlock();
    const pcm = speak(e, job, q) catch |err| return switch (err) {
        error.Cancelled => 1,
        error.ReferenceDuration, error.BadVoicePCM => 2,
        error.InvalidText, error.EmptySpeech, error.UnsupportedLanguage => 3,
        error.LineTooLong, error.TextTooLong, error.BadSpeechTrace => 4,
        error.MissingDictionary, error.BadDictionary, error.FileNotFound, error.OnnxRuntimeMissing, error.JapaneseDictionary => 5,
        error.OutOfMemory => 7,
        else => 6,
    };
    out.* = pcm.ptr;
    count.* = pcm.len;
    return 0;
}

fn speak(e: *Engine, job: *Memory, q: *const Request) ![]f32 {
    const heap = job.allocator();
    var arena = std.heap.ArenaAllocator.init(heap);
    defer arena.deinit();
    const a = arena.allocator();
    const poll = @import("text/root.zig").Poll{ .notify = q.notify, .user = q.user };
    const said = try e.text.phonemes(a, std.mem.span(q.said), std.mem.span(q.said_language), poll);
    const line = try e.text.phonemes(a, std.mem.span(q.text), std.mem.span(q.language), poll);
    try poll.check();
    const variant: []const u8 = if (q.fine != 0) "dev" else "turbo";
    var first = Watch{ .call = q.notify, .user = q.user, .from = 0, .to = 0.55 };
    var plan = try e.semantic.infer(job, q.voice[0..q.frames], said, line, .{ .seed = q.seed, .variant = variant, .progress = .{ .ptr = &first, .notify = Watch.step } });
    defer plan.deinit(heap);
    var second = Watch{ .call = q.notify, .user = q.user, .from = 0.55, .to = 1 };
    return e.acoustic.generate(job, .{
        .prompt = plan.prompt,
        .ref = plan.ref,
        .target = plan.target,
        .tokens = plan.tokens,
        .spec = plan.spec,
        .mel = plan.mel,
        .variant = variant,
        .seed = q.seed,
        .steps = if (q.fine != 0) 32 else 4,
        .cfg = if (q.fine != 0) 1.3 else 0,
        .speed = std.math.clamp(q.speed, 0.6, 1.7),
        .progress = .{ .ptr = &second, .notify = Watch.step },
    });
}
