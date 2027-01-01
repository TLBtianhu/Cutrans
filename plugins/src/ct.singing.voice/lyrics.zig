//! Lyrics as typed become one syllable per note. Small kana and long marks
//! follow the rules of Japanese morae.
const std = @import("std");
const jp = @import("pronunciation.zig");
const S = []const u8;
const A = std.mem.Allocator;

fn extend(previous: S) S {
    const v = jp.vowel(previous);
    return if (v[0] == '-') previous else jp.mora(v);
}
pub fn split(a: A, text: S) ![]const S {
    var out: std.ArrayList(S) = .empty;
    var it = (std.unicode.Utf8View.init(text) catch return error.InvalidText).iterator();
    var join = false;
    while (it.nextCodepoint()) |cp| {
        const kana = if (cp >= 'ァ' and cp <= 'ヶ') cp - 0x60 else cp;
        const token: S = switch (kana) {
            ' ', '\n', '\t', '\r', '　', ',', '.', '!', '?', '|', '/', '、', '。', '！', '？', '・', '，', '「', '」' => {
                join = false;
                continue;
            },
            '休', 'R', 'っ' => "R",
            'ー', '-', '~', '〜' => if (out.items.len == 0) return error.MissingSyllable else extend(out.items[out.items.len - 1]),
            'a'...'z', 'A'...'Q', 'S'...'Z' => blk: {
                const start = it.i - 1;
                while (it.i < text.len and std.ascii.isAlphanumeric(text[it.i])) it.i += 1;
                break :blk jp.mora(text[start..it.i]);
            },
            else => blk: {
                const glyph = try a.alloc(u8, 4);
                const n = try std.unicode.utf8Encode(kana, glyph);
                if (join and std.mem.find(u8, "ぁぃぅぇぉゃゅょゎ", glyph[0..n]) != null) {
                    const last = &out.items[out.items.len - 1];
                    last.* = try std.mem.concat(a, u8, &.{ last.*, glyph[0..n] });
                    join = false;
                    continue;
                }
                break :blk glyph[0..n];
            },
        };
        try out.append(a, token);
        join = token.len == 3 and token[0] >= 0xe3;
    }
    return out.items;
}
test "morae" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const out = try split(arena.allocator(), "きゃー、shiテッto 春");
    const want = [_]S{ "きゃ", "あ", "し", "て", "R", "と", "春" };
    try std.testing.expectEqual(want.len, out.len);
    for (want, out) |x, y| try std.testing.expectEqualStrings(x, y);
    for ([_]S{ "ーあ", " -a", "\n~i", "、〜う" }) |text|
        try std.testing.expectError(error.MissingSyllable, split(arena.allocator(), text));
}
