//! Choose the reference, model and optional adapter only for this action.
//! The recorded recipe is provenance. It never becomes a playback dependency.
const std = @import("std");
const ct = @import("cutrans");
const files = @import("files");
const speech = @import("speech");
const unicode = @import("unicode");
const apple = @import("platform/apple.zig");
const wav = @import("wav.zig");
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
    data: ?S,
    fn load(c: Call, a: A, package: ct.String, prefix: S) !?Cast {
        const path = c.file(package, try std.fmt.allocPrintSentinel(a, "{s}voice.json", .{prefix}, 0)) orelse return null;
        const info = readJson(Voice, a, std.mem.span(path)) orelse return null;
        if (!files.eq(info.format.bytes, "cutrans.gsv5.voice/1") or info.name.bytes.len == 0 or info.language.bytes.len == 0 or info.samples.len == 0) return null;
        const first = info.samples[0];
        if (first.path.bytes.len == 0) return null;
        for ([_]S{ info.name.bytes, info.language.bytes, first.text.bytes, first.path.bytes }) |item| if (std.mem.findScalar(u8, item, 0) != null) return null;
        const file = c.file(package, try std.fmt.allocPrintSentinel(a, "{s}{s}", .{ prefix, first.path.bytes }, 0)) orelse return null;
        return .{ .name = info.name.bytes, .language = info.language.bytes, .said = first.text.bytes, .data = files.file(a, std.mem.span(file), std.math.maxInt(u32)) catch return null };
    }
};
fn field(c: Call, v: V, k: ct.String) S {
    return c.slice(c.get(v, k)) orelse "";
}
fn z(a: A, s: S) ![:0]const u8 {
    return try a.dupeSentinel(u8, s, 0);
}
fn before(_: void, a: S, b: S) bool {
    return std.mem.lessThan(u8, a, b);
}
pub fn samples(c: Call, a: A, v: V) !V {
    const package = "ct.speech.samples";
    const path = c.file(package, "AISHELL-3") orelse return c.fail("还没有安装「示范音色」，请到「插件」页安装");
    const dir = std.c.opendir(path) orelse return c.fail("示范音色里没有可用的录音");
    defer _ = std.c.closedir(dir);
    var names: std.ArrayList(S) = .empty;
    while (std.c.readdir(dir)) |entry| {
        const name = std.mem.sliceTo(&entry.name, 0);
        if (!files.eq(name, ".") and !files.eq(name, "..")) try names.append(a, try a.dupe(u8, name));
    }
    std.mem.sort(S, names.items, {}, before);
    const next = c.clone(v) orelse return null;
    const voices = c.clone(c.get(v, "voices")) orelse return null;
    var added: usize = 0;
    outer: for (names.items) |name| {
        var arena = std.heap.ArenaAllocator.init(c.allocator());
        defer arena.deinit();
        const tmp = arena.allocator();
        const prefix = try std.fmt.allocPrint(tmp, "AISHELL-3/{s}/", .{name});
        const cast = (try Cast.load(c, tmp, package, prefix)) orelse continue;
        const title = cast.name[0 .. std.mem.find(u8, cast.name, " · ") orelse cast.name.len];
        for (0..c.count(voices)) |i| if (c.matches(c.at(voices, i), "name", title)) continue :outer;
        const bytes = cast.data.?;
        const audio = c.buffer(bytes.len) orelse return null;
        @memcpy(audio.bytes, bytes);
        const id = c.store(try std.fmt.allocPrintSentinel(tmp, "{s}.wav", .{title}, 0), audio.value);
        if (id == 0) return null;
        const row = c.object() orelse return null;
        _ = c.putText(row, "name", try z(tmp, title));
        _ = c.putNumber(row, "sample", @floatFromInt(id));
        _ = c.putText(row, "said", try z(tmp, cast.said));
        _ = c.putText(row, "language", try z(tmp, cast.language));
        c.append(voices, row);
        added += 1;
    }
    if (added == 0) return c.fail(if (names.items.len == 0) "示范音色里没有可用的录音" else "示范音色已经都在声库里了");
    c.put(next, "voices", voices);
    return next;
}
fn reject(c: Call, message: ct.String) u64 {
    _ = c.fail(message);
    return 0;
}
fn badSample(c: Call, a: A, name: S, why: S) !u64 {
    return reject(c, try std.fmt.allocPrintSentinel(a, "「{s}」：{s}", .{ name, why }, 0));
}
pub fn perform(c: Call, a: A, v: V, segment: V, args: V, line: [:0]const u8, index: usize, from: f64, to: f64, updated: V) !u64 {
    const ref = c.text(c.get(args, "sample")) orelse "";
    const missing = "找不到配音音色，检查已选的录音或资源包";
    const cast = if (ref[0] != 0) (try Cast.load(c, a, ref, "")) orelse return reject(c, missing) else blk: {
        const row = c.byKey(c.get(v, "voices"), c.text(c.get(segment, "cast")) orelse "") orelse return reject(c, missing);
        const id: u64 = @intFromFloat(c.number(row, "sample"));
        break :blk Cast{ .name = field(c, row, "name"), .language = field(c, row, "language"), .said = field(c, row, "said"), .data = if (id != 0) c.data(c.asset(id)) else null };
    };
    const model = field(c, args, "model");
    const adapter = field(c, args, "adapter");
    const folder = (if (model.len != 0) c.file(try z(a, model), "") else c.file("ct.speech.models", "speech")) orelse return reject(c, "缺少所选语音模型，请安装或重新选择");
    const variant: S = if (model.len != 0) std.fs.path.basename(model) else if (c.number(segment, "fine") != 0) "dev" else "turbo";
    const model_name = if (model.len != 0) model else try std.fmt.allocPrint(a, "ct.speech.models/{s}", .{variant});
    const invalid_model = "语音模型没有对应的 GSV5 底模或配置";
    const details = readJson(Model, a, files.path(a, std.mem.span(folder), "gsv5.json")) orelse return reject(c, invalid_model);
    const mode = details.validMode(variant) orelse return reject(c, invalid_model);
    const tune = if (adapter.len > 0) c.file(try z(a, adapter), "") else null;
    var delta: [64]u8 = undefined;
    if (adapter.len > 0) {
        const failure = "微调权重不可用，请选择 GSV5 LoRA";
        const data = files.file(c.allocator(), std.mem.span(tune orelse return reject(c, failure)), 96 << 20) catch return reject(c, failure);
        defer c.allocator().free(data);
        delta = digest(data);
    }
    const say = speech.entry(c, speech.Say, "say") orelse return reject(c, "缺少本机语音插件 ct.speech");
    const bytes = cast.data orelse return badSample(c, a, cast.name, "这个音色还没有参考录音");
    const buffer = try a.alloc(f32, 48000 * 60 + 1);
    const sample = apple.decode(bytes, buffer) orelse return badSample(c, a, cast.name, "参考录音打不开，请换成 WAV、M4A 或 MP3");
    if (sample.len > 48000 * 60) return badSample(c, a, cast.name, "参考录音太长，请剪到 3 到 10 秒");
    if (sample.len < 48000 * 3 or sample.len > 48000 * 10) return badSample(c, a, cast.name, "参考录音要 3 到 10 秒");
    const spoken = try z(a, cast.language);
    var said = unicode.trim(cast.said);
    if (said.len == 0) {
        const lines = speech.entry(c, speech.Lines, "lines") orelse return reject(c, "缺少本机语音插件 ct.speech");
        const heard = lines(c.raw, sample.ptr, sample.len, 0, spoken, 0, 200, 0, null) orelse return 0;
        var text: std.ArrayList(u8) = .empty;
        for (0..c.count(heard)) |i| try text.appendSlice(a, field(c, c.at(heard, i), "text"));
        said = text.items;
        if (said.len == 0) return reject(c, "没有听出参考录音里说了什么，请写下逐字稿");
    }
    const tag = try std.ascii.allocLowerString(a, field(c, segment, "language"));
    const language: ct.String = if (files.starts(tag, "zh")) "zh" else if (files.starts(tag, "en")) "en" else if (files.starts(tag, "ja")) "ja" else "auto";
    const speed = c.number(segment, "speed");
    const seed: u32 = @intFromFloat(c.number(segment, "seed"));
    var frames: usize = 0;
    const pcm = say(c.raw, sample.ptr, sample.len, try z(a, said), spoken, line, language, speed, seed, @intFromBool(files.eq(mode, "dev")), from, to, &frames, try z(a, model), try z(a, adapter)) orelse return 0;
    defer c.allocator().free(pcm[0..frames]);
    const fingerprint = digest(std.mem.sliceAsBytes(sample));
    const recipe = try std.json.Stringify.valueAlloc(a, .{
        .adapter = adapter,
        .adapterDigest = if (adapter.len > 0) @as(S, &delta) else "",
        .baseDigest = details.sha256.bytes,
        .language = tag,
        .model = model_name,
        .referenceLanguage = cast.language,
        .said = said,
        .sample = if (ref[0] != 0) std.mem.span(ref) else field(c, segment, "cast"),
        .sampleDigest = @as(S, &fingerprint),
        .seed = seed,
        .speed = speed,
        .text = @as(S, line),
    }, .{});
    if (!c.putText(updated, "recipe", try z(a, recipe))) return reject(c, "无法记录配音参数");
    const audio = wav.normalized(c, pcm[0..frames]) orelse return 0;
    return c.store(try std.fmt.allocPrintSentinel(a, "配音-{s}-{d}.wav", .{ cast.name, index + 1 }, 0), audio);
}
