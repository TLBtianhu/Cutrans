//! Qwen2 byte-level BPE for cleaned ForcedAligner words. The pinned
//! vocabulary is ordered by merge rank. Resolve the table once at load
//! time so each utterance only needs integer lookups.
const std = @import("std");
const b = @import("files");
const words = @import("words.zig");
const Ids = std.ArrayList(u32);
const Utf8 = std.unicode.Utf8View;
const Map = std.AutoHashMapUnmanaged(u64, u32);
const timestamp: u32 = 151705;
const vocab_count = 151643;

fn pair(first: u32, second: u32) u64 {
    return (@as(u64, first) << 32) | second;
}

// The 256 single-byte entries in Qwen2/GPT byte order. Nonprintable
// bytes follow the printable ranges, in increasing order.
fn byteId(c: u8) u32 {
    return switch (c) {
        33...126 => c - 33,
        161...172 => c - 161 + 94,
        174...255 => c - 174 + 106,
        0...32 => c + 188,
        127...160 => c - 127 + 221,
        173 => 255,
    };
}

fn file(a: b.A, path: b.S, size: usize, hash: b.S) !b.S {
    const bytes = try b.file(a, path, size);
    var digest: [32]u8 = undefined;
    std.crypto.hash.sha2.Sha256.hash(bytes, &digest, .{});
    if (!b.eq(&std.fmt.bytesToHex(digest, .lower), hash)) return error.InvalidAlignerTokenizer;
    return bytes;
}

/// The vocabulary is one JSON object from piece to number, in rank order.
fn table(a: b.A, raw: b.S) !std.StringArrayHashMapUnmanaged(u32) {
    var out: std.StringArrayHashMapUnmanaged(u32) = .empty;
    try out.ensureTotalCapacity(a, vocab_count);
    var json = std.json.Scanner.initCompleteInput(a, raw);
    if (try json.next() != .object_begin) return error.InvalidAlignerTokenizer;
    while (true) {
        const key = switch (try json.nextAlloc(a, .alloc_if_needed)) {
            .string => |s| s,
            .allocated_string => |s| s,
            .object_end => return out,
            else => return error.InvalidAlignerTokenizer,
        };
        const value = try json.next();
        if (value != .number) return error.InvalidAlignerTokenizer;
        try out.put(a, key, try std.fmt.parseInt(u32, value.number, 10));
    }
}

pub const Tokenizer = struct {
    allocator: b.A,
    pairs: Map,

    pub fn init(a: b.A, model_dir: b.S) !Tokenizer {
        var scratch = std.heap.ArenaAllocator.init(a);
        defer scratch.deinit();
        const tmp = scratch.allocator();
        const raw = try file(tmp, b.path(tmp, model_dir, "vocab.json"), 2776833, "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910");
        const merges = try file(tmp, b.path(tmp, model_dir, "merges.txt"), 1671853, "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5");
        const vocab = try table(tmp, raw);
        var pairs: Map = .empty;
        errdefer pairs.deinit(a);
        try pairs.ensureTotalCapacity(a, vocab_count - 256);
        var rows = std.mem.tokenizeScalar(u8, merges, '\n');
        _ = rows.next(); // #version: 0.2
        var id: u32 = 256;
        while (rows.next()) |row| : (id += 1) {
            const cut = std.mem.findScalar(u8, row, ' ') orelse return error.InvalidAlignerTokenizer;
            const x = vocab.get(row[0..cut]) orelse return error.InvalidAlignerTokenizer;
            const y = vocab.get(row[cut + 1 ..]) orelse return error.InvalidAlignerTokenizer;
            const merged = vocab.keys()[id];
            if (merged.len != row.len - 1 or !b.starts(merged, row[0..cut]) or !b.ends(merged, row[cut + 1 ..])) return error.InvalidAlignerTokenizer;
            pairs.putAssumeCapacity(pair(x, y), id);
        }
        if (id != vocab_count or pairs.count() != vocab_count - 256) return error.InvalidAlignerTokenizer;
        return .{ .allocator = a, .pairs = pairs };
    }

    pub fn deinit(self: *Tokenizer) void {
        self.pairs.deinit(self.allocator);
        self.* = undefined;
    }

    fn piece(self: *const Tokenizer, a: b.A, bytes: b.S, ids: *Ids) !void {
        const base = ids.items.len;
        for (bytes) |c| try ids.append(a, byteId(c));
        while (ids.items.len > base + 1) {
            var rank: u32 = std.math.maxInt(u32);
            var best: usize = 0;
            for (base..ids.items.len - 1) |i| {
                const r = self.pairs.get(pair(ids.items[i], ids.items[i + 1])) orelse continue;
                if (r < rank) {
                    best = i;
                    rank = r;
                }
            }
            if (rank == std.math.maxInt(u32)) break;
            ids.items[best] = rank;
            _ = ids.orderedRemove(best + 1);
        }
    }

    pub fn encode(self: *const Tokenizer, a: b.A, text: b.S, spans: []const words.Span) ![]const u32 {
        var ids: Ids = .empty;
        errdefer ids.deinit(a);
        var cleaned: std.ArrayList(u8) = .empty;
        defer cleaned.deinit(a);
        for (spans) |word| {
            cleaned.clearRetainingCapacity();
            var it = Utf8.initUnchecked(text[word.first..word.last]).iterator();
            while (it.nextCodepointSlice()) |slice| {
                if (words.keep(try std.unicode.utf8Decode(slice))) try cleaned.appendSlice(a, slice);
            }
            if (cleaned.items.len == 0) return error.EmptyAlignmentWord;
            var rest: b.S = cleaned.items;
            while (rest.len > 0) {
                const n = pieceLength(rest);
                try self.piece(a, rest[0..n], &ids);
                rest = rest[n..];
            }
            try ids.appendSlice(a, &.{ timestamp, timestamp });
        }
        return ids.toOwnedSlice(a);
    }
};

// Qwen2 pre-tokenization after cleaning has only letters, numbers and
// ASCII apostrophes. Match suffix contractions before the letter run.
fn pieceLength(s: b.S) usize {
    if (s[0] == '\'') {
        inline for (.{ "'s", "'t", "'re", "'ve", "'m", "'ll", "'d" }) |suffix| {
            if (std.ascii.startsWithIgnoreCase(s, suffix)) return suffix.len;
        }
    }
    var it = Utf8.initUnchecked(s).iterator();
    const first = it.nextCodepoint().?;
    if (words.numeric(first)) return it.i;
    const quotes = first == '\'' and s.len > 1 and s[1] == '\'';
    while (it.i < s.len) {
        const pos = it.i;
        const cp = it.nextCodepoint().?;
        if (words.numeric(cp) or (cp == '\'') != quotes) return pos;
    }
    return s.len;
}

test "Qwen contraction and numeric pre-tokenization" {
    try std.testing.expectEqual(3, pieceLength("can'T"));
    try std.testing.expectEqual(3, pieceLength("'REtest"));
    try std.testing.expectEqual(6, pieceLength("'Neill"));
    try std.testing.expectEqual(1, pieceLength("12345"));
    try std.testing.expectEqual(3, pieceLength("１月"));
}
