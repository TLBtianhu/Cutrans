const std = @import("std");
const c = @import("common.zig");
const gru = @import("gru.zig");
const normalize = @import("en_normalize.zig").normalize;
const Str = c.Str;
const Table = c.Table;
const A = c.A;
const eq = c.eq;
const Word = struct { raw: Str, lower: Str };
const Tags = struct {
    known: Table,
    weights: Table,
    fn score(self: Tags, words: []const Word, index: usize, prev: Str, prev2: Str) !Str {
        const word = words[index].raw;
        if (self.known.get(word)) |t| return t;
        var ctx: [5]Str = undefined;
        for (&ctx, 0..) |*v, k| {
            const i = index + k;
            if (i < 2) {
                v.* = if (i == 0) "-START-" else "-START2-";
                continue;
            }
            if (i >= words.len + 2) {
                v.* = if (i == words.len + 2) "-END-" else "-END2-";
                continue;
            }
            const l = words[i - 2].lower;
            v.* = if (l[0] != '-' and c.contains(l, "-")) "!HYPHEN" else l;
        }
        const features = [_][3]Str{
            .{ "bias", "", "" },                              .{ "i suffix", word[word.len -| 3..], "" }, .{ "i pref1", word[0..1], "" },
            .{ "i-1 tag", prev, "" },                         .{ "i-2 tag", prev2, "" },                  .{ "i tag+i-2 tag", prev, prev2 },
            .{ "i word", ctx[2], "" },                        .{ "i-1 tag+i word", prev, ctx[2] },        .{ "i-1 word", ctx[1], "" },
            .{ "i-1 suffix", ctx[1][ctx[1].len -| 3..], "" }, .{ "i-2 word", ctx[0], "" },                .{ "i+1 word", ctx[3], "" },
            .{ "i+1 suffix", ctx[3][ctx[3].len -| 3..], "" }, .{ "i+2 word", ctx[4], "" },
        };
        var keys: [64]Str = undefined;
        var scores: [64]f64 = @splat(0);
        var n: usize = 0;
        for (features) |f| {
            var buf: [512]u8 = undefined;
            const name = if (f[1].len == 0) f[0] else if (f[2].len == 0) try std.fmt.bufPrint(&buf, "{s} {s}", .{ f[0], f[1] }) else try std.fmt.bufPrint(&buf, "{s} {s} {s}", .{ f[0], f[1], f[2] });
            const row = self.weights.get(name) orelse continue;
            var items = std.mem.tokenizeScalar(u8, row, ' ');
            while (items.next()) |pair| {
                const sep = std.mem.findScalar(u8, pair, '=') orelse return error.BadDictionary;
                const key = pair[0..sep];
                var j: usize = 0;
                while (j < n and !eq(keys[j], key)) j += 1;
                if (j == n) {
                    if (n == keys.len) return error.BadDictionary;
                    keys[n] = key;
                    n += 1;
                }
                scores[j] += try std.fmt.parseFloat(f64, pair[sep + 1 ..]);
            }
        }
        if (n == 0) return error.BadDictionary;
        var best: usize = 0;
        for (1..n) |j| {
            if (scores[j] > scores[best] or (scores[j] == scores[best] and std.mem.order(u8, keys[j], keys[best]) == .gt)) best = j;
        }
        return keys[best];
    }
};
const Splitter = struct {
    uni: Table,
    bi: Table,
    const limit = 24;
    const total = 1024908267229.0;
    const Step = struct { score: f64, length: usize };
    fn freq(table: Table, word: Str) !f64 {
        return if (table.get(word)) |v| try std.fmt.parseFloat(f64, v) else 0;
    }
    // Dynamic programming for wordsegment, conditioned on the preceding word.
    fn split(self: Splitter, a: A, s: Str) ![]const Str {
        const length = s.len;
        if (length > 192) return error.TextTooLong;
        const dp = try a.alloc([limit + 1]Step, length + 1);
        @memset(&dp[length], .{ .score = 0, .length = 0 });
        var i = length;
        while (i != 0) {
            i -= 1;
            var uni: [limit + 1]f64 = undefined;
            for (1..@min(length - i, limit) + 1) |k| {
                const f = try freq(self.uni, s[i .. i + k]);
                uni[k] = if (f != 0) @log10(f / total) else 1.0 - @log10(total) - @as(f64, @floatFromInt(k));
            }
            for (0..@min(i, limit) + 1) |j| {
                var best = Step{ .score = -std.math.inf(f64), .length = 0 };
                const prev = s[i - j .. i];
                const prev_freq = if (j != 0) try freq(self.uni, prev) else 0;
                for (1..@min(length - i, limit) + 1) |k| {
                    var score = uni[k];
                    if (prev_freq != 0) {
                        var buf: [limit * 2 + 1]u8 = undefined;
                        const bigram = try std.fmt.bufPrint(&buf, "{s} {s}", .{ prev, s[i .. i + k] });
                        const bi = try freq(self.bi, bigram);
                        if (bi > 0) score = @log10(bi / prev_freq);
                    }
                    score += dp[i + k][k].score;
                    if (score >= best.score) best = .{ .score = score, .length = k };
                }
                dp[i][j] = best;
            }
        }
        var result: std.ArrayList(Str) = .empty;
        var prev: usize = 0;
        while (i < length) {
            const k = dp[i][prev].length;
            try result.append(a, s[i .. i + k]);
            i += k;
            prev = k;
        }
        return result.items;
    }
};
pub const English = struct {
    cmu: Table,
    names: Table,
    homographs: Table,
    tags: Tags,
    splitter: Splitter,
    model: gru.Model,
    pub fn load(a: A, dir: Str) !English {
        return .{
            .cmu = try Table.load(a, dir, "cmu.tsv"),
            .names = try Table.load(a, dir, "names.tsv"),
            .homographs = try Table.load(a, dir, "homographs.tsv"),
            .tags = .{ .known = try Table.load(a, dir, "tags.tsv"), .weights = try Table.load(a, dir, "tag_weights.tsv") },
            .splitter = .{ .uni = try Table.load(a, dir, "unigrams.txt"), .bi = try Table.load(a, dir, "bigrams.txt") },
            .model = try gru.Model.load(a, dir),
        };
    }
    fn emit(o: *c.Output, s: Str) !void {
        var fields = std.mem.tokenizeScalar(u8, s, ' ');
        while (fields.next()) |ph| {
            if (o.symbols.get(ph) != null) try o.put(ph) else if (eq(ph, "'")) try o.put("-");
        }
    }
    fn query(self: *English, o: *c.Output, word: Str, title: bool) anyerror!void {
        if (word.len > 1) if (self.cmu.get(word)) |pron| return emit(o, pron);
        if (title) if (self.names.get(word)) |pron| return emit(o, pron);
        if (word.len <= 3) {
            for (word, 0..) |b, i| {
                if (b == 'a') try o.put("EY1") else try emit(o, self.cmu.get(word[i .. i + 1]) orelse word[i .. i + 1]);
            }
            return;
        }
        if (std.mem.endsWith(u8, word, "'s") and std.mem.findAny(u8, word[0 .. word.len - 2], "'-") == null) {
            const start = o.phones.items.len;
            try self.query(o, word[0 .. word.len - 2], false);
            if (o.phones.items.len == start) return;
            const last = o.phones.items[o.phones.items.len - 1];
            for ([_]Str{ "P", "T", "K", "F", "TH", "HH" }) |unvoiced| if (last == try o.id(unvoiced)) return o.put("S");
            for ([_]Str{ "S", "Z", "SH", "ZH", "CH", "JH" }) |sibilant| if (last == try o.id(sibilant)) return emit(o, "AH0 Z");
            return o.put("Z");
        }
        var buf: [192]u8 = undefined;
        if (word.len > buf.len) return error.TextTooLong;
        var len: usize = 0;
        for (word) |ch| if (std.ascii.isLower(ch)) {
            buf[len] = ch;
            len += 1;
        };
        const parts = try self.splitter.split(o.a, buf[0..len]);
        if (parts.len <= 1) return self.model.predict(o, word);
        for (parts) |part| try self.query(o, part, false);
    }
    pub fn run(self: *English, o: *c.Output, text: Str) !void {
        const start = o.phones.items.len;
        const norm = try normalize(o.a, text);
        const lower = try std.ascii.allocLowerString(o.a, norm);
        var list: std.ArrayList(Word) = .empty;
        var i: usize = 0;
        var tag = false;
        while (i < norm.len) {
            if (norm[i] == ' ') {
                i += 1;
                continue;
            }
            const begin = i;
            const alphabet = std.ascii.isAlphabetic(norm[i]);
            i += 1;
            if (alphabet) while (i < norm.len) {
                if (std.ascii.isAlphabetic(norm[i]) or ((norm[i] == '\'' or norm[i] == '-' or
                    (norm[i] == '.' and i + 2 < norm.len and std.ascii.isAlphabetic(norm[i + 2]))) and i + 1 < norm.len and std.ascii.isAlphabetic(norm[i + 1])))
                {
                    i += 1;
                } else break;
            };
            if (i - begin > 192) return error.TextTooLong;
            try list.append(o.a, .{ .raw = norm[begin..i], .lower = lower[begin..i] });
            if (self.homographs.get(lower[begin..i]) != null) tag = true;
        }
        var prev: Str = "-START-";
        var prev2: Str = "-START2-";
        for (list.items, 0..) |word, index| {
            if (tag) {
                const pos = try self.tags.score(list.items, index, prev, prev2);
                prev2 = prev;
                prev = pos;
            }
            if (!std.ascii.isAlphabetic(word.raw[0])) {
                try emit(o, word.raw);
            } else if (word.raw.len == 1) {
                try emit(o, if (word.raw[0] == 'A') "EY1" else self.cmu.get(word.lower) orelse return error.BadDictionary);
            } else if (self.homographs.get(word.lower)) |line| {
                var fields = std.mem.splitScalar(u8, line, '|');
                const p1 = fields.next() orelse return error.BadDictionary;
                const p2 = fields.next() orelse return error.BadDictionary;
                const pos = fields.next() orelse return error.BadDictionary;
                try emit(o, if (c.starts(prev, pos) or c.starts(pos, prev)) p1 else p2);
            } else try self.query(o, word.lower, std.ascii.isUpper(word.raw[0]) and eq(word.raw[1..], word.lower[1..]));
        }
        if (o.phones.items.len - start < 4) try o.phones.insert(o.a, start, try o.id(","));
        try o.finish(start, .en, norm, &.{}, &.{});
    }
};
