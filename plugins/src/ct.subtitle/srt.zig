//! UTF-8 SubRip. Accept CR, LF and CRLF on input, always export CRLF.
//! The parser and writer share the same timestamp grammar.
const std = @import("std");
const ct = @import("cutrans");
const unicode = @import("caption").unicode;
const mem = std.mem;
const V = ct.Value;
const Call = ct.Call;
const S = []const u8;
fn problem(c: Call, n: usize, message: S) V {
    var buf: [240]u8 = undefined;
    return c.fail(std.fmt.bufPrintSentinel(&buf, "SRT 第 {d} 条，{s}", .{ n, message }, 0) catch "SRT 格式错误");
}
fn digits(s: S) bool {
    if (s.len == 0) return false;
    for (s) |ch| if (!std.ascii.isDigit(ch)) return false;
    return true;
}
fn millis(s: S) ?u32 {
    if (s.len != 12 and s.len != 13) return null;
    const h = s.len - 10;
    if (s[h] != ':' or s[h + 3] != ':' or s[h + 6] != ',') return null;
    var ms: u32 = 0;
    for ([_]S{ s[0..h], s[h + 1 .. h + 3], s[h + 4 .. h + 6], s[h + 7 ..] }, [_]u32{ 1, 60, 60, 1000 }) |part, base| {
        if (!digits(part)) return null;
        const n = std.fmt.parseInt(u32, part, 10) catch return null;
        if (base == 60 and n >= 60) return null;
        ms = ms * base + n;
    }
    return ms;
}
fn timing(s: S) ?[2]u32 {
    var parts = mem.tokenizeAny(u8, s, " \t");
    const start = millis(parts.next() orelse return null) orelse return null;
    if (!mem.eql(u8, parts.next() orelse return null, "-->")) return null;
    const end = millis(parts.next() orelse return null) orelse return null;
    return if (parts.next() != null) null else .{ start, end };
}
const Lines = struct {
    rest: S,
    fn next(self: *Lines) ?S {
        const s = self.rest;
        if (s.len == 0) return null;
        const at = mem.findAny(u8, s, "\r\n") orelse s.len;
        self.rest = if (at == s.len) "" else if (mem.startsWith(u8, s[at..], "\r\n")) s[at + 2 ..] else s[at + 1 ..];
        return s[0..at];
    }
};
pub fn parse(c: Call, bytes: S) !V {
    if (bytes.len == 0) return problem(c, 1, "文件为空");
    if (mem.findScalar(u8, bytes, 0) != null or !std.unicode.utf8ValidateSlice(bytes)) return problem(c, 1, "文件须为 UTF-8 文本且不能包含空字符");
    var lines = Lines{ .rest = mem.cutPrefix(u8, bytes, "\u{feff}") orelse bytes };
    const cues = c.array() orelse return null;
    var last: u32 = 0;
    var text: std.ArrayList(u8) = .empty;
    defer text.deinit(c.allocator());
    while (lines.next()) |id| {
        if (unicode.trim(id).len == 0) continue;
        const n = c.count(cues) + 1;
        if (n > 2048) return problem(c, n, "最多支持 2048 条字幕");
        if (!digits(mem.trim(u8, id, " \t"))) return problem(c, n, "缺少数字序号");
        const time_line = lines.next() orelse return problem(c, n, "缺少时间行");
        const pair = timing(time_line) orelse return problem(c, n, "时间格式应为 00:00:01,000 --> 00:00:02,000");
        if (pair[1] <= pair[0] or pair[1] > 360000000) return problem(c, n, "结束须晚于开始且不能超过 100 小时");
        if (pair[0] < last) return problem(c, n, "时间倒序或与上一条重叠");
        last = pair[1];
        text.clearRetainingCapacity();
        while (lines.next()) |row| {
            if (unicode.trim(row).len == 0) break;
            if (timing(row) != null) return problem(c, n, "正文中出现时间行，请用空行隔开相邻字幕");
            if (text.items.len != 0) try text.append(c.allocator(), '\n');
            try text.appendSlice(c.allocator(), row);
        }
        if (text.items.len == 0) return problem(c, n, "正文不能为空");
        try text.append(c.allocator(), 0);
        const cue = c.object() orelse return null;
        _ = c.putNumber(cue, "start", @as(f64, @floatFromInt(pair[0])) / 1000);
        _ = c.putNumber(cue, "end", @as(f64, @floatFromInt(pair[1])) / 1000);
        _ = c.putText(cue, "text", @ptrCast(text.items.ptr));
        c.append(cues, cue);
    }
    if (c.count(cues) == 0) return problem(c, 1, "没有字幕");
    return cues;
}
fn stamp(buf: []u8, ms: u32) S {
    return std.fmt.bufPrint(buf, "{d:0>2}:{d:0>2}:{d:0>2},{d:0>3}", .{ ms / 3600000, ms / 60000 % 60, ms / 1000 % 60, ms % 1000 }) catch unreachable;
}
pub fn save(c: Call, v: V, cues: V) !V {
    if (c.count(cues) == 0) return c.fail("时间轴为空");
    var out: std.ArrayList(u8) = .empty;
    defer out.deinit(c.allocator());
    var last: f64 = 0;
    for (0..c.count(cues)) |i| {
        const cue = c.at(cues, i);
        const n = i + 1;
        const start = c.number(cue, "start");
        const end = c.number(cue, "end");
        if (!(start >= last and end <= 360000 and end - start >= 0.001 - 1e-10)) return problem(c, n, "时间须在 0 至 100 小时内，至少持续 1 毫秒，按时序排列且不能重叠");
        const a: u32 = @intFromFloat(@round(start * 1000));
        const b: u32 = @intFromFloat(@round(end * 1000));
        if (a >= b) return problem(c, n, "取整到毫秒后时长为零");
        var left: [13]u8 = undefined;
        var right: [13]u8 = undefined;
        try out.print(c.allocator(), "{d}\r\n{s} --> {s}\r\n", .{ n, stamp(&left, a), stamp(&right, b) });
        const text = c.slice(c.get(cue, "text")) orelse "";
        if (text.len == 0) return problem(c, n, "正文不能为空");
        var lines = mem.splitScalar(u8, text, '\n');
        while (lines.next()) |row| {
            if (unicode.trim(row).len == 0) return problem(c, n, "正文不能含空行");
            if (timing(row) != null) return problem(c, n, "正文中不能出现独立时间行");
            try out.appendSlice(c.allocator(), row);
            try out.appendSlice(c.allocator(), "\r\n");
        }
        try out.appendSlice(c.allocator(), "\r\n");
        last = end;
    }
    const blob = c.buffer(out.items.len) orelse return c.fail("分配 SRT 素材失败");
    @memcpy(blob.bytes, out.items);
    const id = c.store("字幕.srt", blob.value);
    if (id == 0) return c.fail("保存 SRT 素材失败");
    const next = c.clone(v) orelse return null;
    _ = c.putNumber(next, "srt", @floatFromInt(id));
    return next;
}
