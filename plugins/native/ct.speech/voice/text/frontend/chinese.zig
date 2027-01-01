const std = @import("std");
const c = @import("common.zig");
const g2pw = @import("g2pw.zig");
const normalize = @import("zh_normalize.zig").normalize;
const lex = @import("sandhi.zig");
const Str = c.Str;
const Table = c.Table;
const A = c.A;
pub const Chinese = struct {
    t2s: Table,
    s2tw: Table,
    mono: Table,
    poly: Table,
    phones: Table,
    bert: Table,
    lexicon: lex.Lexicon,
    labels: []const Str,
    model: [:0]const u8,
    session: ?g2pw.Session = null,
    pub fn load(a: A, dir: Str) !Chinese {
        const packed_path = try c.path(a, dir, "g2pW.ort");
        const model_path = if (std.c.fopen(packed_path, "rb")) |file| blk: {
            _ = std.c.fclose(file);
            break :blk packed_path;
        } else try c.path(a, dir, "g2pW.onnx");
        return .{
            .t2s = try Table.load(a, dir, "t2s.tsv"),
            .s2tw = try Table.load(a, dir, "s2tw.tsv"),
            .mono = try Table.load(a, dir, "mono.tsv"),
            .poly = try Table.load(a, dir, "poly.tsv"),
            .phones = try Table.load(a, dir, "opencpop.tsv"),
            .bert = try Table.load(a, dir, "bert.tsv"),
            .lexicon = try lex.Lexicon.load(a, dir),
            .labels = try c.lines(a, dir, "labels.txt", g2pw.label_count),
            .model = model_path,
        };
    }
    pub fn deinit(self: *Chinese) void {
        if (self.session) |*s| s.deinit();
    }
    fn token(self: *const Chinese, ch: Str) !i64 {
        return c.num(self.bert.get(ch) orelse "100");
    }
    pub fn run(self: *Chinese, o: *c.Output, text: Str) !void {
        const start = o.phones.items.len;
        const pause: Str = if (c.contains(text, "￥")) "SP2" else if (c.contains(text, "^")) "SP3" else ",";
        const norm = try normalize(o.a, text, self.t2s);
        const n = try std.unicode.utf8CountCodepoints(norm);
        if (n == 0) return;
        if (n > 510) return error.TextTooLong;
        const tokens = try o.a.alloc(i64, n + 2);
        const counts = try o.a.alloc(i64, n);
        tokens[0] = 101;
        tokens[n + 1] = 102;
        var it = (try std.unicode.Utf8View.init(norm)).iterator();
        var i: usize = 0;
        var from: usize = 0;
        while (it.nextCodepointSlice()) |ch| {
            tokens[i + 1] = try self.token(ch);
            const punct = c.contains("!?.,…-", ch);
            counts[i] = if (punct) 1 else 2;
            i += 1;
            if (punct or i == n) {
                const body = norm[from .. it.i - @as(usize, if (punct) ch.len else 0)];
                if (body.len > 0) try self.sentence(o, body, if (punct) ch else "");
                if (punct) try o.put(if (c.eq(ch, ",")) pause else ch);
                from = it.i;
            }
        }
        try o.finish(start, .zh, norm, tokens, counts);
    }
    fn sentence(self: *Chinese, o: *c.Output, s: Str, punct: Str) !void {
        const n = s.len / 3;
        // Scratch contains the large G2PW masks and can be freed after each clause.
        var scratch = std.heap.ArenaAllocator.init(o.a);
        defer scratch.deinit();
        const a = scratch.allocator();
        const trad = try a.alloc(Str, n);
        var i: usize = 0;
        while (i < n) {
            var k = @min(16, n - i);
            while (k != 0) : (k -= 1) {
                if (self.s2tw.get(s[3 * i .. 3 * (i + k)])) |word| {
                    var it = (try std.unicode.Utf8View.init(word)).iterator();
                    for (trad[i .. i + k]) |*t| t.* = it.nextCodepointSlice() orelse return error.BadDictionary;
                    if (it.nextCodepointSlice() != null) return error.BadDictionary;
                    break;
                }
            }
            if (k == 0) {
                trad[i] = s[3 * i ..][0..3];
                k = 1;
            }
            i += k;
        }
        const phon = try a.alloc(lex.Syllable, n);
        var first: usize = n;
        var last: usize = 0;
        var polys: usize = 0;
        for (trad, 0..) |ch, j| {
            if (self.poly.get(ch) != null) {
                polys += 1;
                first = @min(j, first);
                last = j;
            }
            const syll = self.mono.get(ch) orelse self.lexicon.fallback.get(s[j * 3 ..][0..3]) orelse return error.BadDictionary;
            phon[j] = lex.Syllable.parse(syll);
        }
        if (polys > 0) {
            const left = first -| 16;
            const right = @min(n + @as(usize, @intFromBool(punct.len != 0)), last + 17);
            const tokens = try a.alloc(i64, right - left + 2);
            tokens[0] = 101;
            tokens[tokens.len - 1] = 102;
            for (left..right) |j| tokens[j - left + 1] = try self.token(if (j == n) punct else trad[j]);
            const positions = try a.alloc(i64, polys);
            const characters = try a.alloc(i64, polys);
            const probs = try a.alloc(f32, polys * g2pw.label_count);
            @memset(probs, 0);
            var row: usize = 0;
            for (trad, 0..) |ch, j| {
                const line = self.poly.get(ch) orelse continue;
                positions[row] = @intCast(j - left + 1);
                var fields = std.mem.tokenizeScalar(u8, line, ' ');
                characters[row] = try c.num(fields.next() orelse return error.BadDictionary);
                while (fields.next()) |v| {
                    const idx = try c.num(v);
                    if (idx < 0 or idx >= g2pw.label_count) return error.BadDictionary;
                    probs[row * g2pw.label_count + @as(usize, @intCast(idx))] = 1;
                }
                row += 1;
            }
            const ids = try a.alloc(usize, polys);
            try o.poll.check();
            if (self.session == null) self.session = try g2pw.Session.load(self.model);
            try self.session.?.predict(a, tokens, positions, characters, probs, ids, o.poll);
            for (ids, positions) |id, pos| {
                const j = left + @as(usize, @intCast(pos)) - 1;
                if (!c.eq(self.labels[id], "-")) phon[j] = lex.Syllable.parse(self.labels[id]);
            }
        }
        try self.lexicon.apply(a, s, phon);
        for (phon) |p| {
            const row = self.phones.get(p.base) orelse {
                try o.put("UNK");
                try o.put("UNK");
                continue;
            };
            const sep = std.mem.findScalar(u8, row, ' ') orelse return error.BadDictionary;
            try o.put(row[0..sep]);
            var buf: [32]u8 = undefined;
            const tail = try std.fmt.bufPrint(&buf, "{s}{c}", .{ row[sep + 1 ..], p.tone });
            try o.put(tail);
        }
    }
};
