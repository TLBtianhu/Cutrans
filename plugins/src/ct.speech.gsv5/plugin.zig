//! Choose the reference, model and optional adapter only for this action.
//! The recorded recipe is provenance. It never becomes a playback dependency.
const std = @import("std");
const ct = @import("cutrans");
const files = @import("files");
const speech = @import("speech");
const unicode = @import("unicode");
const apple = @import("platform/apple.zig");
const audio = @import("pcm.zig");
const runtime = @import("runtime.zig");
const session = @import("session");
const recognition = @import("recognition");
const Call = ct.Call;
const V = ct.Value;
const S = []const u8;
const A = std.mem.Allocator;

fn digest(bytes: S) [64]u8 {
    var result: [32]u8 = undefined;
    std.crypto.hash.sha2.Sha256.hash(bytes, &result, .{});
    return std.fmt.bytesToHex(result, .lower);
}
fn readJson(comptime T: type, a: A, path: S) ?T {
    const bytes = files.file(a, path, 4 << 20) catch return null;
    return std.json.parseFromSliceLeaky(T, a, bytes, .{ .ignore_unknown_fields = true }) catch null;
}
// Model and voice metadata use JSON strings. Parsing []const u8 also accepts
// arrays of numbers and pulls in f128 conversions unavailable in the plugin.
const Text = struct {
    bytes: S,
    pub fn jsonParse(a: A, source: anytype, options: std.json.ParseOptions) !Text {
        return switch (try source.nextAllocMax(a, options.allocate.?, options.max_value_len.?)) {
            inline .string, .allocated_string => |s| .{ .bytes = s },
            else => error.UnexpectedToken,
        };
    }
};
const Model = struct {
    format: Text,
    sha256: Text,
    modes: std.json.ArrayHashMap(Text),
    fn validMode(self: Model, variant: S) ?S {
        if (!files.eq(self.format.bytes, "cutrans.gsv5.model/1") or self.sha256.bytes.len != 64) return null;
        for (self.sha256.bytes) |ch| if (!std.ascii.isDigit(ch) and !(ch >= 'a' and ch <= 'f')) return null;
        const mode = (self.modes.map.get(variant) orelse return null).bytes;
        return if (files.eq(mode, "turbo") or files.eq(mode, "dev")) mode else null;
    }
};
const Voice = struct { format: Text, name: Text, language: Text, samples: []const struct { text: Text, path: Text } };
const Cast = struct {
    name: S,
    language: S,
    said: S,
    data: S,
    fn load(c: Call, a: A, package: ct.String) !?Cast {
        const path = c.file(package, "voice.json") orelse return null;
        const info = readJson(Voice, a, std.mem.span(path)) orelse return null;
        if (!files.eq(info.format.bytes, "cutrans.gsv5.voice/1") or info.name.bytes.len == 0 or info.language.bytes.len == 0 or info.samples.len == 0) return null;
        const first = info.samples[0];
        if (first.path.bytes.len == 0) return null;
        for ([_]S{ info.name.bytes, info.language.bytes, first.text.bytes, first.path.bytes }) |item| if (std.mem.findScalar(u8, item, 0) != null) return null;
        const file = c.file(package, try z(a, first.path.bytes)) orelse return null;
        return .{ .name = info.name.bytes, .language = info.language.bytes, .said = first.text.bytes, .data = files.file(a, std.mem.span(file), std.math.maxInt(u32)) catch return null };
    }
};
fn field(c: Call, v: V, k: ct.String) S {
    return c.slice(c.get(v, k)) orelse "";
}
fn z(a: A, s: S) ![:0]const u8 {
    return try a.dupeSentinel(u8, s, 0);
}

comptime {
    speech.Synthesize.implement(&synthesize);
}

fn synthesize(raw: *ct.CT, request: V, options: V) callconv(.c) V {
    const c = Call{ .raw = raw };
    var arena = std.heap.ArenaAllocator.init(c.allocator());
    defer arena.deinit();
    return perform(c, arena.allocator(), request, options) catch |err| c.fail(switch (err) {
        error.InvalidVoiceAdapter => "微调权重或基础模型无效。请选择与 GSV5 配套的 LoRA。",
        error.Cancelled => "已取消生成配音",
        error.InvalidInstance => "ct.speech.gsv5 的运行实例声明无效，请检查插件依赖",
        error.InstanceUnavailable => "无法借用 ct.speech.gsv5 的运行实例，请检查语音库是否已加载",
        error.SpeechRuntimeMissing => "缺少语音组件，请重新安装「GSV5 本机配音」插件",
        error.SpeechRuntimeLoad => "语音组件无法载入，需要 Apple 芯片的 Mac",
        error.ModelNotReady => "无法加载所选的 GSV5 发声模型",
        error.OutOfMemory => "内存不足，请缩短这次处理的范围",
        else => "GSV5 语音生成失败",
    });
}

fn badSample(c: Call, a: A, name: S, why: S) !V {
    return c.fail(try std.fmt.allocPrintSentinel(a, "「{s}」：{s}", .{ name, why }, 0));
}

fn perform(c: Call, a: A, request: V, options: V) !V {
    if (c.cancelled()) return error.Cancelled;
    const line = field(c, request, "text");
    if (line.len == 0 or unicode.units(line) > 1000) return c.fail("台词不能为空或超过 1000 个 UTF-16 代码单元");
    const model = c.text(c.get(options, "model")) orelse "";
    if (model[0] == 0) return c.fail("请先选择 GSV5 发声模型");
    const ref = c.text(c.get(options, "sample")) orelse "";
    const recording: u64 = @intFromFloat(c.number(options, "recording"));
    if (ref[0] != 0 and recording != 0) return c.fail("参考音色与参考录音只能选一项");
    if (ref[0] == 0 and recording == 0) return c.fail("请选择参考音色或参考录音");
    const cast = if (ref[0] != 0)
        (try Cast.load(c, a, ref)) orelse return c.fail("找不到配音音色，检查已选的录音或资源包")
    else
        Cast{
            .name = "参考录音",
            .language = field(c, options, "language"),
            .said = field(c, options, "said"),
            .data = c.data(c.asset(recording)) orelse return c.fail("无法读取所选的参考录音"),
        };

    const invalid_model = "语音模型没有对应的 GSV5 底模或配置";
    const config = c.file(model, "gsv5.json") orelse return c.fail(invalid_model);
    const details = readJson(Model, a, std.mem.span(config)) orelse return c.fail(invalid_model);
    const mode = details.validMode(std.fs.path.basename(std.mem.span(model))) orelse return c.fail(invalid_model);
    const adapter = c.text(c.get(options, "adapter")) orelse "";
    var delta: [64]u8 = undefined;
    if (adapter[0] != 0) {
        const failure = "微调权重不可用，请选择 GSV5 LoRA";
        const tune = c.file(adapter, "") orelse return c.fail(failure);
        const data = files.file(c.allocator(), std.mem.span(tune), 96 << 20) catch return c.fail(failure);
        defer c.allocator().free(data);
        delta = digest(data);
    }
    if (c.cancelled()) return error.Cancelled;
    // One extra frame is enough to detect a recording over the limit.
    const buffer = try a.alloc(f32, 48000 * 10 + 1);
    const sample = apple.decode(cast.data, buffer) orelse return badSample(c, a, cast.name, "参考录音打不开，请换成 WAV、M4A 或 MP3");
    if (sample.len < 48000 * 3 or sample.len > 48000 * 10) return badSample(c, a, cast.name, "参考录音要 3 到 10 秒");
    const spoken = try z(a, cast.language);
    var span = session.Span{ .c = c.raw, .from = c.number(request, "from"), .to = c.number(request, "to") };
    var said = unicode.trim(cast.said);
    if (said.len == 0) {
        const lines = recognition.Lines.dynamic(c) orelse return c.fail("缺少本机语音识别插件 ct.speech.asr");
        const split = span.from + (span.to - span.from) * 0.2;
        const heard = lines.invoke(.{ sample.ptr, sample.len, 0, spoken, 0, 200, 0, null, span.from, split }) orelse return null;
        var text: std.ArrayList(u8) = .empty;
        for (0..c.count(heard)) |i| try text.appendSlice(a, field(c, c.at(heard, i), "text"));
        said = unicode.trim(text.items);
        if (said.len == 0) return c.fail("没有听出参考录音里说了什么，请写下逐字稿");
        span.from = split;
    }

    const tag = try std.ascii.allocLowerString(a, field(c, request, "language"));
    const language: ct.String = if (files.starts(tag, "zh")) "zh" else if (files.starts(tag, "en")) "en" else if (files.starts(tag, "ja")) "ja" else "auto";
    const speed = c.number(options, "speed");
    const seed: u32 = @intFromFloat(c.number(options, "seed"));
    var frames: usize = 0;
    var out: ?[*]f32 = null;
    if (c.cancelled()) return error.Cancelled;
    const code = try runtime.speak(c.raw, &.{
        .voice = sample.ptr,
        .frames = sample.len,
        .said = try z(a, said),
        .said_language = spoken,
        .text = try z(a, line),
        .language = language,
        .speed = speed,
        .seed = seed,
        .fine = @intFromBool(files.eq(mode, "dev")),
        .notify = session.notify,
        .user = &span,
    }, model, adapter, &out, &frames);
    if (code != 0) return c.fail(switch (code) {
        1 => "已取消生成配音",
        2 => "参考录音要 3 到 10 秒，只有一个人清楚地说话",
        3 => "台词或参考逐字稿里有读不了的内容",
        4 => "这段台词太长，请拆开",
        5 => "无法加载所选的 GSV5 发声模型",
        else => "本机声库生成失败",
    });
    const pcm = (out orelse return c.fail("GSV5 未生成音频"))[0..frames];
    defer c.allocator().free(pcm);
    if (c.cancelled()) return error.Cancelled;
    const fingerprint = digest(std.mem.sliceAsBytes(sample));
    const recipe = try std.json.Stringify.valueAlloc(a, .{
        .provider = runtime.provider,
        .adapter = std.mem.span(adapter),
        .adapterDigest = if (adapter[0] != 0) @as(S, &delta) else "",
        .baseDigest = details.sha256.bytes,
        .language = tag,
        .model = std.mem.span(model),
        .referenceLanguage = cast.language,
        .said = said,
        .sample = std.mem.span(ref),
        .recording = recording,
        .sampleDigest = @as(S, &fingerprint),
        .seed = seed,
        .speed = speed,
        .text = line,
    }, .{});
    const take = c.object() orelse return null;
    c.put(take, "pcm", audio.normalized(c, pcm) orelse return null);
    if (!c.putNumber(take, "rate", 48000) or !c.putText(take, "recipe", try z(a, recipe))) return c.fail("无法记录配音参数");
    return take;
}
