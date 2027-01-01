// Speech text frontend for GPT-SoVITS v5 (v2 symbol IDs).
const std = @import("std");
const c = @import("frontend/common.zig");
const Chinese = @import("frontend/chinese.zig").Chinese;
const Japanese = @import("frontend/japanese.zig").Japanese;
const English = @import("frontend/english.zig").English;
const A = c.A;
const Str = c.Str;
pub const Language = c.Lang;
pub const Segment = c.Segment;
pub const Result = c.Result;
pub const Poll = c.Poll;

/// A handle is single-worker. Dictionaries and model sessions are reused between calls.
pub const Frontend = struct {
    arena: std.heap.ArenaAllocator,
    dictionaries: [3]?std.heap.ArenaAllocator = @splat(null),
    dir: Str,
    symbols: c.Table,
    zh: ?Chinese = null,
    ja: ?Japanese = null,
    en: ?English = null,
    pub fn init(allocator: A, data_path: Str) !Frontend {
        var arena = std.heap.ArenaAllocator.init(allocator);
        errdefer arena.deinit();
        const a = arena.allocator();
        const dir = try a.dupe(u8, data_path);
        const symbols = try c.Table.load(a, dir, "symbols.tsv");
        return .{ .arena = arena, .dir = dir, .symbols = symbols };
    }
    /// Reading sessions refer to the dictionaries. Close them before returning
    /// the arenas. emit() recreates only the languages the next line uses.
    pub fn shrink(self: *Frontend) void {
        if (self.zh) |*zh| zh.deinit();
        if (self.ja) |*ja| ja.deinit();
        self.zh = null;
        self.ja = null;
        self.en = null;
        for (&self.dictionaries) |*dict| if (dict.*) |*arena| arena.deinit();
        self.dictionaries = @splat(null);
    }
    pub fn deinit(self: *Frontend) void {
        self.shrink();
        self.arena.deinit();
        self.* = undefined;
    }
    /// Use an arena for one request. All returned slices belong to that arena.
    pub fn phonemes(self: *Frontend, arena: A, text: Str, lang: Str, poll: Poll) !Result {
        try poll.check();
        const language: ?Language = if (c.eq(lang, "auto")) null else std.meta.stringToEnum(Language, lang) orelse return error.UnsupportedLanguage;
        if (text.len > 65536) return error.TextTooLong;
        const view = std.unicode.Utf8View.init(text) catch return error.InvalidText;
        var it = view.iterator();
        var norm: c.Buf = .empty;
        var space = false;
        var speech = false;
        var last: Str = "";
        while (it.nextCodepointSlice()) |ch| {
            const u = c.cp(ch);
            if (whitespace(u)) {
                space = true;
                continue;
            }
            if (u == 0) return error.InvalidText;
            if (space and norm.items.len > 0) try norm.append(arena, ' ');
            space = false;
            if (speechCharacter(u)) speech = true;
            last = ch;
            try c.append(&norm, arena, ch);
        }
        if (!speech) return error.EmptySpeech;
        if (!c.contains("，。？！,.?!;；…", last)) try c.append(&norm, arena, if (language == .en) "." else "。");
        const result = try self.split(arena, norm.items, language, poll);
        if (result.phones.len < 6 and !c.starts(text, ".")) {
            const prefix = try std.mem.concat(arena, u8, &.{ ".", norm.items });
            return self.split(arena, prefix, language, poll);
        }
        return result;
    }
    fn split(self: *Frontend, a: A, text: Str, lang: ?Language, poll: Poll) !Result {
        var o = c.Output{ .a = a, .symbols = self.symbols, .poll = poll };
        if (lang == .en) try self.emit(&o, .en, text) else if (lang) |language| try self.clause(&o, text, language) else {
            var from: usize = 0;
            var it = (try std.unicode.Utf8View.init(text)).iterator();
            while (it.nextCodepointSlice()) |ch| {
                if (c.contains("。！？!?", ch)) {
                    try self.clause(&o, text[from..it.i], null);
                    from = it.i;
                }
            }
            if (from < text.len) try self.clause(&o, text[from..], null);
        }
        if (o.phones.items.len == 0) return error.EmptySpeech;
        return .{ .phones = o.phones.items, .segments = o.segments.items };
    }
    fn clause(self: *Frontend, o: *c.Output, text: Str, lang: ?Language) !void {
        var asian = false;
        var latin = false;
        var kana = false;
        var it = (try std.unicode.Utf8View.init(text)).iterator();
        while (it.nextCodepoint()) |u| {
            if (japanese(u)) asian = true;
            if (u >= 0x3041 and u <= 0x30ff) kana = true;
            if (u < 128 and std.ascii.isAlphabetic(@intCast(u))) latin = true;
        }
        if (!asian and latin) return self.emit(o, .en, text);
        const base = lang orelse if (kana) Language.ja else Language.zh;
        var pos: usize = 0;
        while (pos < text.len) {
            const start = pos;
            const en = std.ascii.isAlphabetic(text[pos]);
            if (!en) {
                while (pos < text.len and !std.ascii.isAlphabetic(text[pos])) pos += 1;
            } else {
                while (pos < text.len) {
                    if (std.ascii.isAlphabetic(text[pos])) {
                        pos += 1;
                        continue;
                    }
                    if (std.mem.findScalar(u8, " '-", text[pos]) != null and pos + 1 < text.len and std.ascii.isAlphabetic(text[pos + 1])) {
                        pos += 1;
                        continue;
                    }
                    break;
                }
            }
            const part = std.mem.trim(u8, text[start..pos], " ");
            if (part.len > 0) try self.emit(o, if (en) .en else base, part);
        }
    }
    fn emit(self: *Frontend, o: *c.Output, lang: Language, text: Str) !void {
        try o.poll.check();
        switch (lang) {
            inline else => |key| {
                const slot = &@field(self, @tagName(key));
                if (slot.* == null) {
                    // A dictionary may have read several tables before a budget
                    // refusal. Keep its pages only after the entire load succeeds.
                    var arena = std.heap.ArenaAllocator.init(self.arena.child_allocator);
                    errdefer arena.deinit();
                    slot.* = try @TypeOf(slot.*.?).load(arena.allocator(), self.dir);
                    self.dictionaries[@backingInt(key)] = arena;
                }
                try o.poll.check();
                try slot.*.?.run(o, text);
            },
        }
    }
};
fn japanese(u: u21) bool {
    return (u >= 0x4e00 and u <= 0x9fff) or (u >= 0x3041 and u <= 0x30ff);
}
fn speechCharacter(u: u21) bool {
    return switch (u) {
        'a'...'z', 'A'...'Z', '0'...'9', 0xc0...0xd6, 0xd8...0xf6, 0xf8...0x2af, 0x370...0x52f, 0x2460...0x2469, 0x3007, 0x3041...0x3096, 0x30a1...0x30fa, 0x4e00...0x9fff, 0xff10...0xff19, 0xff21...0xff3a, 0xff41...0xff5a, 0xff66...0xff9d => true,
        else => false,
    };
}
fn whitespace(u: u21) bool {
    return switch (u) {
        9...13, 28...32, 0x85, 0xa0, 0x1680, 0x2000...0x200a, 0x2028, 0x2029, 0x202f, 0x205f, 0x3000 => true,
        else => false,
    };
}
