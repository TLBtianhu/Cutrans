// UTF-8 and immutable dictionaries shared by the three frontends.
const std = @import("std");
pub const A = std.mem.Allocator;
pub const Str = []const u8;
pub const Phones = std.ArrayList(i64);
pub const Buf = std.ArrayList(u8);
pub const Lang = enum { zh, ja, en };
pub const Segment = struct {
    language: Lang,
    normalized: Str,
    start: usize,
    len: usize,
    tokens: []const i64 = &.{},
    counts: []const i64 = &.{},
};
pub const Result = struct { phones: []const i64, segments: []const Segment };
pub fn eq(a: Str, b: Str) bool {
    return std.mem.eql(u8, a, b);
}
pub fn starts(a: Str, b: Str) bool {
    return std.mem.startsWith(u8, a, b);
}
pub fn contains(a: Str, b: Str) bool {
    return b.len > 0 and std.mem.find(u8, a, b) != null;
}
pub fn first(s: Str) Str {
    return if (s.len == 0) "" else s[0..(std.unicode.utf8ByteSequenceLength(s[0]) catch unreachable)];
}
pub fn cp(s: Str) u21 {
    return std.unicode.utf8Decode(first(s)) catch unreachable;
}
pub fn append(b: *Buf, a: A, s: Str) !void {
    try b.appendSlice(a, s);
}
pub fn num(s: Str) !i64 {
    return std.fmt.parseInt(i64, s, 10) catch return error.BadDictionary;
}
pub fn path(a: A, dir: Str, file: Str) ![:0]const u8 {
    if (std.mem.findScalar(u8, dir, 0) != null) return error.InvalidPath;
    return std.fmt.allocPrintSentinel(a, "{s}/{s}", .{ dir, file }, 0);
}
extern "c" fn fopen([*:0]const u8, [*:0]const u8) ?*std.c.FILE;
extern "c" fn fseek(*std.c.FILE, c_long, c_int) c_int;
extern "c" fn ftell(*std.c.FILE) c_long;
extern "c" fn fread([*]u8, usize, usize, *std.c.FILE) usize;
extern "c" fn fclose(*std.c.FILE) c_int;
pub fn read(a: A, dir: Str, file: Str) ![]align(4) const u8 {
    const fp = fopen(try path(a, dir, file), "rb") orelse return error.MissingDictionary;
    defer _ = fclose(fp);
    if (fseek(fp, 0, 2) != 0) return error.BadDictionary;
    const size = ftell(fp);
    if (size <= 0 or size > 128 * 1024 * 1024 or fseek(fp, 0, 0) != 0) return error.BadDictionary;
    const bytes = try a.alignedAlloc(u8, .@"4", @intCast(size));
    if (fread(bytes.ptr, 1, bytes.len, fp) != bytes.len) return error.BadDictionary;
    return bytes;
}
pub fn lines(a: A, dir: Str, file: Str, n: usize) ![]const Str {
    const bytes = try read(a, dir, file);
    var it = std.mem.tokenizeScalar(u8, bytes, '\n');
    const out = try a.alloc(Str, n);
    for (out) |*line| line.* = it.next() orelse return error.BadDictionary;
    if (it.next() != null) return error.BadDictionary;
    return out;
}
// 32-bit offsets into the file keep the Jieba and English lexicons compact.
pub const Table = struct {
    data: Str,
    slots: []u32,
    sep: u8,
    pub fn load(a: A, dir: Str, file: Str) !Table {
        const bytes = try read(a, dir, file);
        const n = std.mem.countScalar(u8, bytes, '\n') + 1;
        const count = try std.math.ceilPowerOfTwo(usize, n + n / 2 + 2);
        const self = Table{ .data = bytes, .slots = try a.alloc(u32, count), .sep = if (eq(file, "jieba.txt")) ' ' else '\t' };
        @memset(self.slots, 0);
        var offset: usize = 0;
        var it = std.mem.splitScalar(u8, bytes, '\n');
        while (it.next()) |line| {
            defer offset += line.len + 1;
            if (line.len == 0) continue;
            const i = std.mem.findScalar(u8, line, self.sep) orelse return error.BadDictionary;
            const idx = self.index(line[0..i]);
            self.slots[idx] = @intCast(offset + 1);
        }
        return self;
    }
    fn index(self: Table, key: Str) usize {
        const mask = self.slots.len - 1;
        var i = std.hash.Wyhash.hash(0, key) & mask;
        while (self.slots[i] != 0) : (i = (i + 1) & mask) {
            const data = self.data[self.slots[i] - 1 ..];
            if (data.len > key.len and data[key.len] == self.sep and starts(data, key)) break;
        }
        return i;
    }
    pub fn get(self: Table, key: Str) ?Str {
        const pos = self.slots[self.index(key)];
        if (pos == 0) return null;
        const s = self.data[pos + key.len ..];
        return std.mem.trimEnd(u8, s[0 .. std.mem.findScalar(u8, s, '\n') orelse s.len], "\r");
    }
};
// This check belongs to the current utterance. No dictionary, session or
// worker thread may keep a pointer into its caller after phonemes returns.
pub const Poll = struct {
    user: ?*anyopaque = null,
    notify: ?*const fn (?*anyopaque, f64, [*:0]const u8) callconv(.c) c_int = null,

    pub fn stopped(self: Poll) bool {
        const notify = self.notify orelse return false;
        return notify(self.user, 0, "") == 0;
    }
    pub fn check(self: Poll) !void {
        if (self.stopped()) return error.Cancelled;
    }
};
pub const Output = struct {
    poll: Poll = .{},
    a: A,
    symbols: Table,
    phones: Phones = .empty,
    segments: std.ArrayList(Segment) = .empty,
    pub fn id(o: *const Output, sym: Str) !i64 {
        return num(o.symbols.get(sym) orelse o.symbols.get("UNK") orelse return error.BadDictionary);
    }
    pub fn put(o: *Output, sym: Str) !void {
        try o.phones.append(o.a, try o.id(sym));
    }
    pub fn finish(o: *Output, start: usize, lang: Lang, norm: Str, tokens: []const i64, counts: []const i64) !void {
        if (start == o.phones.items.len) return;
        try o.segments.append(o.a, .{ .language = lang, .normalized = norm, .start = start, .len = o.phones.items.len - start, .tokens = tokens, .counts = counts });
    }
};
pub fn punct(s: Str) Str {
    return switch (cp(s)) {
        '：', '；', '，', '、', '·' => ",",
        '。' => ".",
        '！' => "!",
        '？' => "?",
        else => s,
    };
}
pub fn squash(a: A, s: Str, en: bool) !Str {
    var buf: Buf = .empty;
    var prev = false;
    var iter = (try std.unicode.Utf8View.init(s)).iterator();
    while (iter.nextCodepointSlice()) |c| {
        const now = contains("!?….,-", c);
        if (!now or !prev) try append(&buf, a, c);
        prev = now or (en and eq(c, " "));
    }
    return buf.items;
}
