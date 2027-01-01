//! Word boundaries in the original UTF-8 input. Only the text sent to
//! the tokenizer is stripped of punctuation, never the source offsets.
const std = @import("std");
const b = @import("files");
const Utf8 = std.unicode.Utf8View;
pub const Span = struct { first: usize, last: usize };
const Language = enum { zh, ja, en };

pub fn han(cp: u21) bool {
    return switch (cp) {
        0x3400...0x4dbf, 0x4e00...0x9fff, 0xf900...0xfaff, 0x20000...0x2a6df, 0x2a700...0x2b73f, 0x2b740...0x2b81f, 0x2b820...0x2ceaf => true,
        else => false,
    };
}

fn language(view: Utf8, tag: b.S) !Language {
    const short = tag[0 .. std.mem.findScalar(u8, tag, '-') orelse tag.len];
    if (std.ascii.eqlIgnoreCase(short, "auto")) {
        var it = view.iterator();
        var lang: Language = .en;
        while (it.nextCodepoint()) |c| {
            if (c >= 0x3040 and c <= 0x30ff) return .ja;
            if (han(c)) lang = .zh;
        }
        return lang;
    }
    inline for (.{ Language.zh, Language.en, Language.ja }) |lang| {
        if (std.ascii.eqlIgnoreCase(short, @tagName(lang))) return lang;
    }
    return error.AlignmentLanguage;
}

const tokenizer = @import("platform/tokenizer.zig");
const member = tokenizer.member;
const dictionary = tokenizer.dictionary;

// CoreFoundation's letter set (5) also includes combining marks (8).
// Excluding those gives Unicode categories L* and N* as in Qwen3.
pub fn keep(cp: u21) bool {
    return cp == '\'' or (member(cp, 10) and !member(cp, 8));
}
pub fn numeric(cp: u21) bool {
    return cp != '\'' and !member(cp, 5) and member(cp, 10);
}

// Keep display line breaks out of a word. Mandarin timestamps stay
// character-granular regardless of how this dictionary groups terms.
pub fn lexical(a: b.A, text: b.S) ![]const Span {
    const view = try Utf8.init(text);
    if (text.len == 0) return &.{};
    return dictionary(a, view, switch (try language(view, "auto")) {
        .zh => "zh_CN",
        .ja => "ja_JP",
        .en => "en_US",
    });
}
pub fn isMandarin(text: b.S, tag: b.S) !bool {
    return try language(try Utf8.init(text), tag) == .zh;
}

pub fn split(a: b.A, text: b.S, tag: b.S) ![]const Span {
    const view = try Utf8.init(text);
    const lang = try language(view, tag);
    if (text.len == 0) return &.{};
    if (lang == .ja) return dictionary(a, view, "ja_JP");
    var out: std.ArrayList(Span) = .empty;
    errdefer out.deinit(a);
    var it = view.iterator();
    var run: ?Span = null;
    while (it.i < text.len) {
        const start = it.i;
        const cp = it.nextCodepoint().?;
        if (han(cp)) {
            if (run) |word| try out.append(a, word);
            run = null;
            try out.append(a, .{ .first = start, .last = it.i });
        } else if (keep(cp)) {
            if (run == null) run = .{ .first = start, .last = it.i };
            run.?.last = it.i;
        } else if (lang == .zh or member(cp, 3)) {
            if (run) |word| try out.append(a, word);
            run = null;
        }
    }
    if (run) |word| try out.append(a, word);
    return out.toOwnedSlice(a);
}

test "UTF-8 boundaries, punctuation and English contractions" {
    const a = std.testing.allocator;
    const text = "🤝 相比 AI can't 10.3kg! 𠀀";
    const result = try split(a, text, "en-US");
    defer a.free(result);
    const words = [_]b.S{ "相", "比", "AI", "can't", "10.3kg", "𠀀" };
    try std.testing.expectEqual(words.len, result.len);
    for (words, result) |word, r| try std.testing.expectEqualStrings(word, text[r.first..r.last]);
    try std.testing.expectError(error.AlignmentLanguage, split(a, text, "xx"));
    try std.testing.expectError(error.InvalidUtf8, split(a, "\xff", "zh"));
}
test "Japanese tokenizer uses byte offsets for supplementary characters" {
    const a = std.testing.allocator;
    const text = "☀️🌸今日はいい天気ですね。駅まで歩いて行きましょう。";
    const result = try split(a, text, "auto");
    defer a.free(result);
    var joined: std.ArrayList(u8) = .empty;
    defer joined.deinit(a);
    for (result) |r| {
        try joined.appendSlice(a, text[r.first..r.last]);
    }
    try std.testing.expectEqualStrings("今日はいい天気ですね駅まで歩いて行きましょう", joined.items);
}
