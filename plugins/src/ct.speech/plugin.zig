//! Speech for other packages, called by symbol. A caller hands over mono
//! 48 kHz sound and gets caption lines back, with a time for every word.
const std = @import("std");
const ct = @import("cutrans");
const lines = @import("lines.zig");
const runtime = @import("runtime.zig");
const V = ct.Value;

fn report(raw: *anyopaque, x: f64, message: [:0]const u8) bool {
    return notify(raw, x, message.ptr) != 0;
}

const missing = "还没有安装语音模型，请到「插件」页安装「语音模型」";

fn explain(err: anyerror) [:0]const u8 {
    return switch (err) {
        error.InvalidVoiceAdapter => "微调权重或基础模型无效。请选择与 GSV5 配套的 LoRA。",
        error.Cancelled => "已取消",
        error.SpeechRuntimeMissing => "语音组件不完整，请重新安装「本机语音」插件",
        error.SpeechRuntimeLoad => "语音组件无法载入，需要 Apple 芯片的 Mac",
        error.ModelNotReady, error.FileNotFound, error.InvalidVocabulary, error.InvalidAlignerTokenizer => missing,
        error.NothingHeard => "没有听出任何字。请检查音频和语言",
        error.EmptyScript => "文稿里没有可以对齐的字",
        error.ScriptTooLong => "文稿和录音太长，请分成几段对齐",
        error.OutOfMemory => "内存不足，请缩短这次处理的范围",
        error.TranscriptionFailed, error.AlignmentFailed => "识别中断，请重试或缩短范围",
        else => "语音处理失败",
    };
}

fn number(c: *ct.CT, obj: V, key: [*:0]const u8, x: f64) void {
    c.put.?(c, obj, key, c.num.?(c, @round(x * 1000) / 1000));
}
fn string(c: *ct.CT, a: std.mem.Allocator, obj: V, key: [*:0]const u8, s: []const u8) !void {
    c.put.?(c, obj, key, c.str.?(c, try a.dupeSentinel(u8, s, 0)));
}

/// `script` is an array of strings to time, or NULL to write down what is
/// heard. Returns [{text,start,end,unsure,words:[{text,start,end}]}].
export fn ct_speech_lines(c: *ct.CT, pcm: [*]const f32, frames: usize, start: f64, language: [*:0]const u8, sung: c_int, width: c_int, tidy: c_int, script: V) V {
    var arena = std.heap.ArenaAllocator.init((ct.Call{ .raw = c }).allocator());
    defer arena.deinit();
    const a = arena.allocator();
    return run(c, a, pcm[0..frames], start, .{
        .language = std.mem.span(language),
        .width = @intCast(std.math.clamp(width, 4, 200)),
        .tidy = tidy != 0,
        .sung = sung != 0,
    }, script) catch |err| c.fail.?(c, explain(err).ptr);
}

fn run(c: *ct.CT, a: std.mem.Allocator, pcm: []const f32, start: f64, o: lines.Options, script: V) !V {
    const dir = runtime.models(c, "speech/Models") orelse return error.ModelNotReady;
    var span = Span{ .c = c, .from = 0, .to = 1 };
    const progress = lines.Progress{ .context = &span, .report = report };
    const list = if (script) |s| blk: {
        const rows = try a.alloc([]const u8, c.count.?(s));
        for (rows, 0..) |*row, i| {
            const text = c.text.?(c.at.?(s, i));
            row.* = if (text) |t| std.mem.span(@as([*:0]const u8, @ptrCast(t))) else "";
        }
        break :blk try lines.follow(c, a, dir, pcm, start, rows, o, progress);
    } else try lines.transcribe(c, a, dir, pcm, start, o, progress);
    const out = c.array.?(c);
    for (list) |line| {
        const row = c.object.?(c);
        try string(c, a, row, "text", line.text);
        number(c, row, "start", line.start);
        number(c, row, "end", line.end);
        c.put.?(c, row, "unsure", c.boolean.?(c, @intFromBool(line.unsure)));
        const words = c.array.?(c);
        for (line.words) |w| {
            const item = c.object.?(c);
            try string(c, a, item, "text", w.text);
            number(c, item, "start", w.start);
            number(c, item, "end", w.end);
            c.append.?(c, words, item);
        }
        c.put.?(c, row, "words", words);
        c.append.?(c, out, row);
    }
    return out;
}

fn notify(raw: ?*anyopaque, x: f64, message: [*:0]const u8) callconv(.c) c_int {
    const span: *Span = @ptrCast(@alignCast(raw));
    // Every stage of the engine counts from zero. The job only moves forward.
    span.seen = @max(span.seen, span.from + (span.to - span.from) * std.math.clamp(x, 0, 1));
    return span.c.progress.?(span.c, @min(span.seen, 1), message);
}
const Span = struct { c: *ct.CT, from: f64, to: f64, seen: f64 = 0 };

/// Read `text` in the voice of a 3 to 10 second recording. Returns mono 48 kHz
/// PCM owned by the call allocator, or NULL after reporting the problem.
export fn ct_speech_say(c: *ct.CT, voice: [*]const f32, frames: usize, said: [*:0]const u8, said_language: [*:0]const u8, text: [*:0]const u8, language: [*:0]const u8, speed: f64, seed: u32, fine: c_int, from: f64, to: f64, count: *usize, model: ct.String, adapter: ct.String) ?[*]f32 {
    var span = Span{ .c = c, .from = from, .to = to };
    var out: ?[*]f32 = null;
    const code = runtime.speak(c, &.{
        .voice = voice,
        .frames = frames,
        .said = said,
        .said_language = said_language,
        .text = text,
        .language = language,
        .speed = speed,
        .seed = seed,
        .fine = if (fine != 0) 1 else 0,
        .notify = notify,
        .user = &span,
    }, model, adapter, &out, count) catch |err| {
        _ = c.fail.?(c, explain(err).ptr);
        return null;
    };
    if (code == 0) return out;
    _ = c.fail.?(c, ([_][:0]const u8{ "已取消生成配音", "参考录音要 3 到 10 秒，只有一个人清楚地说话", "台词或参考逐字稿里有读不了的内容", "这段台词太长，请拆开", missing, "本机声库生成失败" })[@intCast(std.math.clamp(code - 1, 0, 5))].ptr);
    return null;
}
