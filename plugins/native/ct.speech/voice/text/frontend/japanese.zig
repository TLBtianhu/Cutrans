// Open JTalk full-context labels -> GPT-SoVITS consonants, vowels and accent marks.
const std = @import("std");
const c = @import("common.zig");
const nani = @import("nani.zig");
const Str = c.Str;
extern "c" fn ctjt_open([*:0]const u8, [*:0]const u8) ?*anyopaque;
extern "c" fn ctjt_close(*anyopaque) void;
extern "c" fn ctjt_labels_v2(*anyopaque, [*:0]const u8, *[*c][*c]const u8, *anyopaque, *const @TypeOf(nani.Lookup.callback)) c_int;
pub const Japanese = struct {
    handle: *anyopaque,
    lookup: nani.Lookup,
    pub fn load(a: c.A, dir: Str) !Japanese {
        const d = try c.path(a, dir, "ja");
        const u = try c.path(a, dir, "ja/user.dict");
        return .{ .lookup = try nani.Lookup.init(a, dir), .handle = ctjt_open(d, u) orelse return error.JapaneseDictionary };
    }
    pub fn deinit(self: *Japanese) void {
        ctjt_close(self.handle);
        self.lookup.deinit();
    }
    pub fn run(self: *Japanese, o: *c.Output, text: Str) !void {
        const start = o.phones.items.len;
        const norm = try c.squash(o.a, text, false);
        var buf: c.Buf = .empty;
        var it = (try std.unicode.Utf8View.init(norm)).iterator();
        while (it.nextCodepointSlice()) |ch| {
            switch (c.cp(ch)) {
                '％' => try c.append(&buf, o.a, "パーセント"),
                'a'...'z', 'A'...'Z', '0'...'9', 0x3005, 0x3040...0x30ff, 0x4e00...0x9fff, 0xff10...0xff19, 0xff21...0xff3a, 0xff41...0xff5a, 0xff66...0xff9d => try c.append(&buf, o.a, ch),
                else => {
                    try self.piece(o, buf.items);
                    buf.clearRetainingCapacity();
                    if (!c.eq(ch, " ")) try o.put(c.punct(ch));
                },
            }
        }
        try self.piece(o, buf.items);
        try o.finish(start, .ja, norm, &.{}, &.{});
    }
    fn piece(self: *Japanese, o: *c.Output, s: Str) !void {
        if (s.len == 0) return;
        if (s.len > 1536) return error.TextTooLong;
        var labels: [*c][*c]const u8 = null;
        const count = ctjt_labels_v2(self.handle, try o.a.dupeSentinel(u8, s, 0), &labels, &self.lookup, nani.Lookup.callback);
        if (count < 0) return error.JapaneseAnalysis;
        if (count <= 2) return;
        if (labels == null) return error.JapaneseAnalysis;
        var prev = accent(std.mem.span(labels[1]));
        for (1..@as(usize, @intCast(count - 1))) |i| {
            const current: Str = std.mem.span(labels[i]);
            const from = (std.mem.findScalar(u8, current, '-') orelse return error.JapaneseAnalysis) + 1;
            const end = std.mem.findScalarPos(u8, current, from, '+') orelse return error.JapaneseAnalysis;
            const p = current[from..end];
            const f = prev;
            prev = accent(std.mem.span(labels[i + 1]));
            if (c.eq(p, "pau")) {
                try o.put("_");
                continue;
            }
            const lowered = [_]u8{std.ascii.toLower(if (p.len == 0) 0 else p[0])};
            const ph = if (c.contains("AEIOU", p)) &lowered else p;
            try o.put(ph);
            if (f[2] == 1 and prev[1] == 1 and c.contains("aeiouNcl", ph)) {
                try o.put("#");
            } else if (f[0] == 0 and prev[1] == f[1] + 1 and f[1] != f[3]) {
                try o.put("]");
            } else if (f[1] == 1 and prev[1] == 2) try o.put("[");
        }
    }
};
fn accent(label: Str) [4]i32 {
    var out: [4]i32 = @splat(-50);
    const a = std.mem.find(u8, label, "/A:") orelse return out;
    var fields = std.mem.tokenizeAny(u8, label[a + 3 ..], "+/");
    for (out[0..3]) |*el| el.* = std.fmt.parseInt(i32, fields.next() orelse return out, 10) catch -50;
    const f = std.mem.find(u8, label, "/F:") orelse return out;
    const rest = label[f + 3 ..];
    out[3] = std.fmt.parseInt(i32, rest[0 .. std.mem.findScalar(u8, rest, '_') orelse return out], 10) catch -50;
    return out;
}
