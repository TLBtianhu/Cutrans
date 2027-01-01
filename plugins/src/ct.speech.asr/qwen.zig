//! Read the pinned Qwen3-ASR / ForcedAligner directly from local data files.
//! The engine owns the model, while returned text belongs to the caller.
const std = @import("std");
const downsample = @import("resample.zig").downsample;
const Allocator = std.mem.Allocator;
const Bytes = []const u8;

const native = @import("runtime.zig");
const ct = @import("cutrans");

fn openModel(call: *ct.CT, a: Allocator, dir: Bytes, aligner: bool) !native.SpeechHandle {
    if (dir.len == 0 or std.mem.findScalar(u8, dir, 0) != null) return error.ModelNotReady;
    const file = try std.fs.path.joinZ(a, &.{ dir, "model.safetensors" });
    defer a.free(file);
    return native.speech(call, file.ptr, aligner);
}

fn checkAudio(pcm: []const f32) !bool {
    if (pcm.len == 0 or pcm.len > 120 * 48000) return error.InvalidAudioLength;
    var nonzero = false;
    for (pcm) |x| {
        if (!std.math.isFinite(x)) return error.InvalidAudio;
        nonzero = nonzero or x != 0;
    }
    return nonzero;
}

pub const Aligner = struct {
    allocator: Allocator,
    model: native.SpeechHandle,

    pub fn init(call: *ct.CT, allocator: Allocator, model_dir: Bytes) !Aligner {
        return .{ .allocator = allocator, .model = try openModel(call, allocator, model_dir, true) };
    }

    pub fn deinit(self: *Aligner) void {
        self.model.close();
        self.* = undefined;
    }

    /// Input is text BPE IDs interleaved with timestamp tokens (151705).
    /// Return one 80 ms bin per timestamp token. The caller repairs outliers.
    pub fn predict(self: *const Aligner, pcm48mono: []const f32, pad16: usize, ids: []const u32, timestamps: []u32) !void {
        if (pad16 > 3840 or ids.len > 8192 or timestamps.len == 0 or
            std.mem.countScalar(u32, ids, 151705) != timestamps.len) return error.InvalidAlignment;
        if (!try checkAudio(pcm48mono)) return error.NoSpeech;
        const n = (pcm48mono.len + 2) / 3;
        const audio = try self.allocator.alloc(f32, n + 3840);
        defer self.allocator.free(audio);
        @memset(audio[0..pad16], 0);
        downsample(pcm48mono, audio[pad16..][0..n]);
        @memset(audio[pad16 + n ..], 0);
        if (self.model.session.value.api.@"align"(self.model.session.value.raw, audio.ptr, @intCast(audio.len), ids.ptr, @intCast(ids.len), timestamps.ptr, @intCast(timestamps.len)) != 0)
            return error.AlignmentFailed;
    }
};

fn promptCode(language: Bytes) !u32 {
    const tag = std.mem.sliceTo(language, '-');
    if (std.ascii.eqlIgnoreCase(tag, "zh")) return 8453;
    if (std.ascii.eqlIgnoreCase(tag, "en")) return 6364;
    if (std.ascii.eqlIgnoreCase(tag, "ja")) return 10769;
    if (std.ascii.eqlIgnoreCase(tag, "auto")) return 0;
    return error.UnsupportedLanguage;
}

// Byte-level BPE maps non-printable bytes to code points starting at U+0100.
// Decode only after joining the generated tokens. A multibyte character can
// be split across tokens even for a valid transcript.
const reverse = blk: {
    var result: [324]u16 = @splat(256);
    var extra: usize = 256;
    for (0..256) |byte| {
        switch (byte) {
            33...126, 161...172, 174...255 => result[byte] = byte,
            else => {
                result[extra] = byte;
                extra += 1;
            },
        }
    }
    break :blk result;
};

fn unescapeToken(target: []u8, token: Bytes) !Bytes {
    var chars = (try std.unicode.Utf8View.init(token)).iterator();
    var n: usize = 0;
    while (chars.nextCodepoint()) |cp| {
        if (cp >= reverse.len or reverse[cp] > 255 or n >= target.len) return error.InvalidVocabulary;
        target[n] = @intCast(reverse[cp]);
        n += 1;
    }
    if (n == 0) return error.InvalidVocabulary;
    return target[0..n];
}

const Vocabulary = struct {
    const count = 151643;
    allocator: Allocator,
    pieces: []Bytes,
    storage: []u8,

    pub fn deinit(self: *Vocabulary) void {
        self.allocator.free(self.pieces);
        self.allocator.free(self.storage);
    }

    pub fn init(a: Allocator, dir: Bytes) !Vocabulary {
        var arena = std.heap.ArenaAllocator.init(a);
        defer arena.deinit();
        const tmp = arena.allocator();
        const file = try std.fs.path.join(tmp, &.{ dir, "vocab.json" });
        const source = try @import("files").file(tmp, file, 3 * 1024 * 1024);
        const storage = try a.alloc(u8, source.len);
        errdefer a.free(storage);
        const pieces = try a.alloc(Bytes, count);
        errdefer a.free(pieces);
        @memset(pieces, "");
        var json = std.json.Scanner.initCompleteInput(tmp, source);
        defer json.deinit();
        if (try json.next() != .object_begin) return error.InvalidVocabulary;
        var offset: usize = 0;
        for (0..count) |_| {
            const token = switch (try json.nextAlloc(tmp, .alloc_if_needed)) {
                .string => |s| s,
                .allocated_string => |s| s,
                else => return error.InvalidVocabulary,
            };
            const number = try json.next();
            if (number != .number) return error.InvalidVocabulary;
            const index = try std.fmt.parseInt(usize, number.number, 10);
            if (index >= count or pieces[index].len != 0) return error.InvalidVocabulary;
            pieces[index] = try unescapeToken(storage[offset..], token);
            offset += pieces[index].len;
        }
        if (try json.next() != .object_end or try json.next() != .end_of_document) return error.InvalidVocabulary;
        return .{ .allocator = a, .pieces = pieces, .storage = storage };
    }

    fn decode(self: Vocabulary, a: Allocator, ids: []const u32) !Bytes {
        const start = if (std.mem.findScalar(u32, ids, 151704)) |index| index + 1 else 0;
        var output: std.ArrayList(u8) = .empty;
        defer output.deinit(a);
        for (ids[start..]) |id| {
            if (id < self.pieces.len) try output.appendSlice(a, self.pieces[id]);
        }
        const text = std.mem.trim(u8, output.items, " \r\n\t");
        if (!std.unicode.utf8ValidateSlice(text) or std.mem.findScalar(u8, text, 0) != null) return error.InvalidTranscript;
        return a.dupe(u8, text);
    }
};

const Words = native.Table(Vocabulary, "qwen3-asr-vocabulary/1");
pub const Engine = struct {
    allocator: Allocator,
    model: native.SpeechHandle,
    vocab: Words.Handle,

    pub fn init(call: *ct.CT, allocator: Allocator, model_dir: Bytes) !Engine {
        const model = try openModel(call, allocator, model_dir, false);
        errdefer model.close();
        return .{ .allocator = allocator, .model = model, .vocab = try Words.open(call, model_dir) };
    }

    pub fn deinit(self: *Engine) void {
        self.vocab.close();
        self.model.close();
        self.* = undefined;
    }

    pub fn transcribe(self: *const Engine, arena: Allocator, pcm48mono: []const f32, language: Bytes) !Bytes {
        const prompt = try promptCode(language);
        if (!try checkAudio(pcm48mono)) return "";
        const n = (pcm48mono.len + 2) / 3;
        const audio = try self.allocator.alloc(f32, @max(16000, n));
        defer self.allocator.free(audio);
        downsample(pcm48mono, audio[0..n]);
        @memset(audio[n..], 0);
        var tokens: [512]u32 = undefined;
        const size = self.model.session.value.api.asr(self.model.session.value.raw, audio.ptr, @intCast(audio.len), prompt, &tokens, tokens.len);
        if (size == -2) return error.TranscriptTooLong;
        if (size < 0 or size > tokens.len) return error.TranscriptionFailed;
        return self.vocab.value.data.decode(arena, tokens[0..@intCast(size)]);
    }
};

test "language, BPE space, split UTF-8 and auto language prefix" {
    const a = std.testing.allocator;
    try std.testing.expectEqual(@as(u32, 8453), try promptCode("zh-CN"));
    try std.testing.expectEqual(@as(u32, 10769), try promptCode("ja"));
    try std.testing.expectEqual(@as(u32, 6364), try promptCode("en"));
    try std.testing.expectEqual(@as(u32, 0), try promptCode("auto"));
    try std.testing.expectError(error.UnsupportedLanguage, promptCode("xx"));
    var storage: [16]u8 = undefined;
    try std.testing.expectEqualStrings(" A\n", try unescapeToken(&storage, "ĠAĊ"));
    var pieces = [_]Bytes{ "language English", " \xe4", "\xb8\xad\n" };
    const vocab = Vocabulary{ .allocator = a, .pieces = &pieces, .storage = &storage };
    const transcript = try vocab.decode(a, &.{ 0, 151704, 1, 2 });
    defer a.free(transcript);
    try std.testing.expectEqualStrings("中", transcript);
}

test "invalid audio never reaches inference" {
    try std.testing.expectError(error.InvalidAudioLength, checkAudio(&.{}));
    try std.testing.expectError(error.InvalidAudio, checkAudio(&.{std.math.nan(f32)}));
    try std.testing.expect(!try checkAudio(&.{ 0, 0, 0 }));
}
