//! Segment boundaries, whitespace and UTF-16 offsets for captions and speech.
const std = @import("std");
pub fn newline(ch: u21) bool {
    return switch (ch) {
        10...13, 0x85, 0x2028, 0x2029 => true,
        else => false,
    };
}
pub fn trim(s: []const u8) []const u8 {
    var it = std.unicode.Utf8View.initUnchecked(s).iterator();
    var start: ?usize = null;
    var end: usize = 0;
    while (it.i < s.len) {
        const pos = it.i;
        const ch = it.nextCodepoint().?;
        switch (ch) {
            9...13, 32, 0x85, 0xa0, 0x1680, 0x2000...0x200a, 0x2028, 0x2029, 0x202f, 0x205f, 0x3000 => continue,
            else => {},
        }
        if (start == null) start = pos;
        end = it.i;
    }
    return s[start orelse 0 .. end];
}
pub fn units(s: []const u8) usize {
    return std.unicode.calcUtf16LeLen(s) catch unreachable;
}
