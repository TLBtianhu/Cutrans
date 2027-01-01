//! Speech for other packages, called by symbol. A caller hands over mono
//! 48 kHz sound and gets caption lines back, with a time for every word.
const std = @import("std");
const ct = @import("cutrans");
const lines = @import("lines.zig");
const runtime = @import("runtime.zig");
const session = @import("session");
const recognition = @import("recognition");
const V = ct.Value;

comptime {
    recognition.Lines.implement(&recognize);
}

fn report(raw: *anyopaque, x: f64, message: [:0]const u8) bool {
    return session.notify(raw, x, message.ptr) != 0;
}

const missing = "还没有安装语音模型，请到「插件」页安装「语音模型」";

fn explain(err: anyerror) [:0]const u8 {
    return switch (err) {
        error.Cancelled => "已取消",
        error.MissingMLX => "无法打开 ct.mlx，请检查 MLX 计算库及其附件",
        error.InvalidInstance => "ct.speech.asr 的运行实例声明无效，请检查插件依赖",
        error.InstanceUnavailable => "无法借用 ct.speech.asr 的运行实例，请检查语音库是否已加载",
        error.SpeechRuntimeMissing => "语音组件不完整，请重新安装「本机语音识别」插件",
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
fn recognize(c: *ct.CT, pcm: [*]const f32, frames: usize, start: f64, language: [*:0]const u8, sung: c_int, width: c_int, tidy: c_int, script: V, from: f64, to: f64) callconv(.c) V {
    var arena = std.heap.ArenaAllocator.init((ct.Call{ .raw = c }).allocator());
    defer arena.deinit();
    const a = arena.allocator();
    var span = session.Span{ .c = c, .from = from, .to = to };
    return run(c, a, pcm[0..frames], start, .{
        .language = std.mem.span(language),
        .width = @intCast(std.math.clamp(width, 4, 200)),
        .tidy = tidy != 0,
        .sung = sung != 0,
    }, script, .{ .context = &span, .report = report }) catch |err| c.fail.?(c, explain(err).ptr);
}

fn run(c: *ct.CT, a: std.mem.Allocator, pcm: []const f32, start: f64, o: lines.Options, script: V, progress: lines.Progress) !V {
    const dir = runtime.models(c, "speech/Models") orelse return error.ModelNotReady;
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
