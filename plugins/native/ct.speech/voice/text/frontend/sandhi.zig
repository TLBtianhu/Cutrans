// Word segmentation and tone changes. Input is a punctuation-free run of
// simplified BMP Han characters, so each character occupies three UTF-8 bytes.
const std = @import("std");
const c = @import("common.zig");
const Str = c.Str;
const eq = c.eq;
const has = c.contains;
pub const Syllable = struct {
    base: Str,
    tone: u8,
    pub fn parse(s: Str) Syllable {
        if (s.len > 1 and s[s.len - 1] >= '1' and s[s.len - 1] <= '5') return .{ .base = s[0 .. s.len - 1], .tone = s[s.len - 1] };
        return .{ .base = s, .tone = '5' };
    }
};
const Word = struct {
    start: usize,
    end: usize,
    pos: Str,
    fn bytes(w: Word, s: Str) Str {
        return s[3 * w.start .. 3 * w.end];
    }
};
fn at(s: Str, i: usize) Str {
    return s[i * 3 ..][0..3];
}
fn pair(s: Str) Str {
    return s[s.len -| 6..];
}
const nums = "零一二三四五六七八九十百千万亿两";
fn numeric(s: Str) bool {
    for (0..s.len / 3) |i| if (!has(nums, at(s, i))) return false;
    return true;
}
pub const Lexicon = struct {
    jieba: c.Table,
    sandhi: c.Table,
    erhua: c.Table,
    correction: c.Table,
    fallback: c.Table,
    pub fn load(a: c.A, dir: Str) !Lexicon {
        return .{ .jieba = try c.Table.load(a, dir, "jieba.txt"), .sandhi = try c.Table.load(a, dir, "sandhi.tsv"), .erhua = try c.Table.load(a, dir, "erhua.tsv"), .correction = try c.Table.load(a, dir, "correction.tsv"), .fallback = try c.Table.load(a, dir, "fallback.tsv") };
    }
    fn third(self: Lexicon, word: Str) bool {
        for (0..word.len / 3) |i| {
            const syll = self.fallback.get(at(word, i)) orelse return false;
            if (!std.mem.endsWith(u8, syll, "3")) return false;
        }
        return true;
    }
    fn cut(self: Lexicon, a: c.A, s: Str) ![]Word {
        const n = s.len / 3;
        const dp = try a.alloc(f64, n + 1);
        const words = try a.alloc(Word, n);
        dp[n] = 0;
        var i = n;
        while (i > 0) {
            i -= 1;
            dp[i] = -std.math.inf(f64);
            for (i + 1..@min(n, i + 16) + 1) |end| {
                const row = self.jieba.get(s[3 * i .. 3 * end]) orelse if (end == i + 1) "1 x" else continue;
                const sep = std.mem.findScalar(u8, row, ' ') orelse return error.BadDictionary;
                const freq = try c.num(row[0..sep]);
                const value = @log(@as(f64, @floatFromInt(@max(1, freq)))) - @log(60101967.0) + dp[end];
                if (value >= dp[i]) {
                    dp[i] = value;
                    words[i] = .{ .start = i, .end = end, .pos = row[sep + 1 ..] };
                }
            }
        }
        var count: usize = 0;
        while (i < n) {
            const word = words[i];
            words[count] = word;
            i = word.end;
            count += 1;
        }
        // Merge words in the same order as the upstream tone modifier.
        for (0..7) |phase| {
            var k: usize = 0;
            i = 0;
            var joined = false;
            while (i < count) : (i += 1) {
                var word = words[i];
                const now = word.bytes(s);
                if (k == 0) {
                    words[k] = word;
                    k += 1;
                    continue;
                }
                const prev = &words[k - 1];
                const last = prev.bytes(s);
                const merge = switch (phase) {
                    0 => eq(last, "不"),
                    1 => eq(now, "一") and i + 1 < count and eq(last, words[i + 1].bytes(s)) and eq(prev.pos, "v") and eq(words[i + 1].pos, "v"),
                    2 => eq(last, "一"),
                    3 => eq(last, now),
                    4, 5 => !joined and last.len + now.len <= 9 and !(last.len == 6 and eq(at(last, 0), at(last, 1))) and
                        (if (phase == 4) self.third(last) and self.third(now) else self.third(last[last.len - 3 ..]) and self.third(now[0..3])),
                    6 => eq(now, "儿"),
                    else => unreachable,
                };
                joined = merge;
                if (merge) {
                    if (phase == 1) {
                        i += 1;
                        word = words[i];
                    }
                    if (phase == 0) prev.pos = word.pos;
                    prev.end = word.end;
                } else {
                    words[k] = word;
                    k += 1;
                }
            }
            count = k;
        }
        return words[0..count];
    }
    fn neutral(self: Lexicon, s: Str) bool {
        return eq(self.sandhi.get(s) orelse "", "neutral") or eq(self.sandhi.get(pair(s)) orelse "", "neutral");
    }
    pub fn apply(self: Lexicon, a: c.A, s: Str, pinyin: []Syllable) !void {
        const words = try self.cut(a, s);
        for (words) |word| {
            const w = word.bytes(s);
            const sy = pinyin[word.start..word.end];
            if (self.correction.get(w)) |line| {
                var it = std.mem.tokenizeScalar(u8, line, ' ');
                for (sy) |*p| p.* = Syllable.parse(it.next() orelse break);
            } else for (sy, 0..) |*p, i| {
                if (self.correction.get(at(w, i))) |v| p.* = Syllable.parse(v);
            }
            self.tones(w, word.pos, sy);
        }
    }
    fn tones(self: Lexicon, w: Str, pos: Str, p: []Syllable) void {
        const n = p.len;
        const last = at(w, n - 1);
        const final = &p[n - 1].tone;
        const strong = eq(self.sandhi.get(w) orelse "", "strong");
        if (n == 3 and eq(at(w, 1), "不")) {
            p[1].tone = '5';
        } else for (0..n - 1) |i| {
            if (eq(at(w, i), "不") and p[i + 1].tone == '4') p[i].tone = '2';
        }
        if (n == 3 and eq(at(w, 1), "一") and eq(at(w, 0), last)) {
            p[1].tone = '5';
        } else if (c.starts(w, "第一")) {
            p[1].tone = '1';
        } else if (!numeric(w)) for (0..n - 1) |i| {
            if (eq(at(w, i), "一")) p[i].tone = if (p[i + 1].tone == '4') '2' else '4';
        };
        if (!strong and pos.len != 0 and has("nva", pos[0..1])) for (1..n) |j| {
            if (eq(at(w, j), at(w, j - 1))) p[j].tone = '5';
        };
        if (has("吧呢哈啊呐噻嘛吖嗨呐哦哒额滴哩哟喽啰耶喔诶的地得", last) or
            (n == 1 and has("了着过", w) and (eq(pos, "ul") or eq(pos, "uz") or eq(pos, "ug"))) or
            (n > 1 and has("们子", last) and (eq(pos, "r") or eq(pos, "n")) and !strong) or
            (n > 1 and has("上下里", last) and (eq(pos, "s") or eq(pos, "l") or eq(pos, "f"))) or
            (n > 1 and has("来去", last) and has("上下进出回过起开", at(w, n - 2))) or self.neutral(w)) final.* = '5';
        if (std.mem.find(u8, w, "个")) |offset| {
            if (n == 1 or (offset >= 3 and has(nums ++ "几有两半多各整每做是", w[offset - 3 .. offset]))) p[offset / 3].tone = '5';
        }
        if (n == 2 or n == 4) {
            var k: usize = 0;
            while (k < n) : (k += 2) {
                if (p[k].tone == '3' and p[k + 1].tone == '3') p[k].tone = '2';
            }
        } else if (n == 3) {
            const split_left = self.jieba.get(w[0..6]) != null;
            if (split_left and self.neutral(w[0..6])) p[1].tone = '5';
            const all_third = p[0].tone == '3' and p[1].tone == '3' and p[2].tone == '3';
            if (p[0].tone == '3' and p[1].tone == '3' and (split_left or p[2].tone != '3')) p[0].tone = '2';
            if (p[1].tone == '3' and p[2].tone == '3' and (!split_left or all_third)) p[1].tone = '2';
        }
        if (eq(last, "儿") and eq(p[n - 1].base, "er")) {
            if (final.* == '1') final.* = '2';
            const rule = self.erhua.get(w) orelse "";
            if (!eq(rule, "1") and (eq(rule, "0") or eq(pos, "a") or eq(pos, "j") or eq(pos, "nr"))) return;
            if (n >= 2 and (final.* == '2' or final.* == '5') and !eq(self.erhua.get(pair(w)) orelse "", "0")) final.* = p[n - 2].tone;
        }
    }
};
