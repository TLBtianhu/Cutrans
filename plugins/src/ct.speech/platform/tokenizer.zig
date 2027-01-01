//! CoreFoundation token boundaries are UTF-16 offsets. Expose UTF-8 spans.
const std = @import("std");
const b = @import("files");
const Utf8 = std.unicode.Utf8View;
const Span = @import("../words.zig").Span;
const CF = *const anyopaque;
const Range = extern struct { location: isize, length: isize };
extern "c" fn CFCharacterSetGetPredefined(isize) CF;
extern "c" fn CFCharacterSetIsLongCharacterMember(CF, u32) u8;
extern "c" fn CFStringCreateWithBytes(?CF, [*]const u8, isize, u32, u8) ?CF;
extern "c" fn CFLocaleCreate(?CF, CF) ?CF;
extern "c" fn CFStringTokenizerCreate(?CF, CF, Range, usize, CF) ?CF;
extern "c" fn CFStringTokenizerAdvanceToNextToken(CF) usize;
extern "c" fn CFStringTokenizerGetCurrentTokenRange(CF) Range;
extern "c" fn CFRelease(CF) void;
pub fn member(cp: u21, set: isize) bool {
    return CFCharacterSetIsLongCharacterMember(CFCharacterSetGetPredefined(set), cp) != 0;
}

fn cfString(text: b.S) !CF {
    return CFStringCreateWithBytes(null, text.ptr, @intCast(text.len), 0x08000100, 0) orelse error.JapaneseTokenizer;
}

pub fn dictionary(a: b.A, view: Utf8, tag: b.S) ![]const Span {
    // CFStringTokenizer reports UTF-16 ranges. Build a single map back
    // to byte positions, accounting for non-BMP scalar values.
    const offsets = try a.alloc(usize, view.bytes.len + 1);
    defer a.free(offsets);
    var it = view.iterator();
    var count: usize = 0;
    offsets[0] = 0;
    while (it.nextCodepoint()) |cp| {
        if (cp > 0xffff) {
            count += 1;
            offsets[count] = offsets[count - 1];
        }
        count += 1;
        offsets[count] = it.i;
    }
    const sentence = try cfString(view.bytes);
    defer CFRelease(sentence);
    const id = try cfString(tag);
    defer CFRelease(id);
    const locale = CFLocaleCreate(null, id) orelse return error.JapaneseTokenizer;
    defer CFRelease(locale);
    const tok = CFStringTokenizerCreate(null, sentence, .{ .location = 0, .length = @intCast(count) }, 0, locale) orelse return error.JapaneseTokenizer;
    defer CFRelease(tok);
    var out: std.ArrayList(Span) = .empty;
    errdefer out.deinit(a);
    while (CFStringTokenizerAdvanceToNextToken(tok) != 0) {
        const r = CFStringTokenizerGetCurrentTokenRange(tok);
        if (r.location < 0 or r.length <= 0 or r.location + r.length > count) return error.JapaneseTokenizer;
        const first = offsets[@intCast(r.location)];
        const last = offsets[@intCast(r.location + r.length)];
        var letters = Utf8.initUnchecked(view.bytes[first..last]).iterator();
        while (letters.nextCodepoint()) |cp| {
            if (@import("../words.zig").keep(cp)) {
                try out.append(a, .{ .first = first, .last = last });
                break;
            }
        }
    }
    return out.toOwnedSlice(a);
}
