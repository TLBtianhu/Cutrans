const std = @import("std");
const ct = @import("cutrans");
const recognition = @import("recognition");
const unicode = caption.unicode;
const hearing = @import("hearing");
const graphics = caption.graphics;
const srt = @import("srt.zig");
const alignment = @import("alignment.zig");
const caption = @import("caption");
const shift = @import("shift");
const V = ct.Value;
const Call = ct.Call;
const S = []const u8;
fn f(n: anytype) f64 {
    return @floatFromInt(n);
}
fn text(c: Call, row: V) S {
    return c.slice(c.get(row, "text")) orelse "";
}
fn issue(c: Call, i: usize, msg: S) V {
    var buf: [192]u8 = undefined;
    return c.str(std.fmt.bufPrintSentinel(&buf, "第 {d} 句{s}", .{ i + 1, msg }, 0) catch "字幕内容无效");
}
fn validateLines(c: Call, rows: V) V {
    var last: f64 = 0;
    for (0..c.count(rows)) |i| {
        const line = c.at(rows, i);
        const start = c.number(line, "start");
        const end = c.number(line, "end");
        if (start < last or end - start < 0.001 - 1e-10) return issue(c, i, "与前句重叠或短于 1 毫秒");
        const s = text(c, line);
        if (unicode.units(s) > 4096 or std.mem.findScalar(u8, s, '\r') != null) return issue(c, i, "应含 1 至 4096 个字符且不含空行");
        var parts = std.mem.splitScalar(u8, s, '\n');
        while (parts.next()) |part| if (unicode.trim(part).len == 0) return issue(c, i, "中有空行");
        last = end;
    }
    return null;
}
export fn ct_validate(raw: *ct.CT, v: V) V {
    const c = Call{ .raw = raw };
    inline for (.{ "color", "boxColor", "strokeColor", "fillColor" }, .{ "文字颜色", "字幕底色", "描边颜色", "唱到的颜色" }) |key, title|
        if (caption.rgb(c, v, key) == null) return c.str("请按 #RRGGBB 输入" ++ title);
    if (unicode.trim(c.slice(c.get(v, "font")) orelse "").len == 0) return c.str("请指定字体名");
    if (validateLines(c, c.get(v, "cues"))) |msg| return msg;
    const proposals = c.get(v, "suggestions");
    var seen: std.StringHashMapUnmanaged(void) = .empty;
    defer seen.deinit(c.allocator());
    for (0..c.count(proposals)) |i| {
        const key = c.slice(c.get(c.at(proposals, i), "cue")) orelse "";
        const result = seen.getOrPut(c.allocator(), key) catch return c.str("内存不足");
        if (key.len == 0 or result.found_existing) return c.str("每条建议须对应不同的原句");
    }
    return validateLines(c, proposals);
}
fn cue(c: Call, start: f64, end: f64, s: V) V {
    const out = c.object() orelse return null;
    _ = c.putNumber(out, "start", start);
    _ = c.putNumber(out, "end", end);
    c.put(out, "text", s);
    return out;
}
fn replace(c: Call, v: V, lines: V) V {
    const next = c.clone(v) orelse return null;
    c.put(next, "cues", lines orelse return null);
    c.put(next, "suggestions", c.array() orelse return null);
    return next;
}
fn hear(c: Call, v: V, args: V, script: V, old: V) V {
    const lines = recognition.Lines.dynamic(c) orelse return c.fail("缺少本机语音识别插件 ct.speech.asr");
    const begin = c.number(args, "start");
    const found = blk: {
        var sound: hearing.Samples = .{};
        defer sound.deinit();
        if (hearing.read(c, @intFromFloat(c.number(v, "audio")), begin, c.number(args, "end"), .mono, &sound)) |msg| return c.fail(msg);
        const samples = sound.list.items;
        const width: c_int = if (script != null) 200 else @intFromFloat(c.number(args, "width"));
        break :blk lines.invoke(.{
            samples.ptr,                               samples.len, begin,                                     c.text(c.get(args, "language")) orelse "auto",
            @intFromBool(c.number(args, "sung") != 0), width,       @intFromBool(c.number(args, "tidy") != 0), script,
            0,                                         1,
        }) orelse return null;
    };
    if (c.count(found) == 0) return c.fail("没有听出可以写成字幕的内容");
    if (c.count(found) > 2048) return c.fail("结果超过 2048 句，请分段识别");
    const cues = c.array() orelse return null;
    var last: f64 = 0;
    for (0..c.count(found)) |i| {
        const line = c.at(found, i);
        const start = @max(last, c.number(line, "start"));
        const end = @max(start + 0.002, c.number(line, "end"));
        const row = (if (i < c.count(old)) c.clone(c.at(old, i)) else c.object()) orelse return null;
        _ = c.putNumber(row, "start", start);
        _ = c.putNumber(row, "end", end);
        c.put(row, "text", c.get(line, "text"));
        _ = c.putBool(row, "unsure", c.number(line, "unsure") != 0);
        // Word offsets follow the line when it moves.
        const words = c.array() orelse return null;
        const list = c.get(line, "words");
        for (0..c.count(list)) |k| {
            const w = c.at(list, k);
            c.append(words, cue(c, c.number(w, "start") - start, c.number(w, "end") - start, c.get(w, "text")) orelse return null);
        }
        c.put(row, "words", words);
        c.append(cues, row);
        last = end;
    }
    return replace(c, v, cues);
}
fn scriptRows(c: Call, s: S) !V {
    const rows = c.array() orelse return null;
    var it = std.unicode.Utf8View.initUnchecked(s).iterator();
    var begin: usize = 0;
    while (true) {
        const end = it.i;
        const ch = it.nextCodepoint();
        if (ch != null and !unicode.newline(ch.?)) continue;
        const row = unicode.trim(s[begin..end]);
        if (row.len > 0) {
            const z = try c.allocator().dupeSentinel(u8, row, 0);
            defer c.allocator().free(z);
            c.append(rows, c.str(z) orelse return null);
            if (c.count(rows) > 2048) break;
        }
        if (ch == null) break;
        begin = it.i;
    }
    return rows;
}
fn accept(c: Call, v: V, cues: V) V {
    const suggestions = c.get(v, "suggestions");
    const count = c.count(suggestions);
    if (count == 0) return c.fail("请先生成当前稿件的对齐建议");
    const lines = c.clone(cues) orelse return null;
    for (0..count) |i| {
        const p = c.at(suggestions, i);
        const key = c.text(c.get(p, "cue")) orelse return null;
        const old = c.byKey(cues, key) orelse return c.fail("建议对应的原句已经删除");
        if (!c.matches(p, "text", text(c, old)) or
            c.number(p, "oldStart") != c.number(old, "start") or c.number(p, "oldEnd") != c.number(old, "end"))
            return c.fail(c.text(issue(c, i, "建议对应的原文或时间已经修改，请先复核")) orelse return null);
        const row = c.clone(old) orelse return null;
        c.put(row, "start", c.get(p, "start"));
        c.put(row, "end", c.get(p, "end"));
        c.setByKey(lines, key, row);
    }
    if (validateLines(c, lines)) |msg| return c.fail(c.text(msg) orelse return null);
    return replace(c, v, lines);
}
fn action(c: Call, name: ct.String, v: V, args: V) !V {
    if (ct.equal(name, "recognize")) return hear(c, v, args, null, null);
    const cues = c.get(v, "cues");
    if (ct.equal(name, "follow") or ct.equal(name, "script")) {
        const rows = (try scriptRows(c, text(c, args))) orelse return null;
        const count = c.count(rows);
        if (ct.equal(name, "follow")) {
            if (count > 2048) return c.fail("文稿最多 2048 行");
            if (count != 0) return hear(c, v, args, rows, null);
            if (c.count(cues) == 0) return c.fail("请先贴上文稿，或写几句字幕");
            for (0..c.count(cues)) |i| c.append(rows, c.get(c.at(cues, i), "text"));
            return hear(c, v, args, rows, cues);
        }
        const start = c.number(args, "start");
        const end = c.number(args, "end");
        if (count == 0 or count > 2048 or end - start < f(count) * 0.001) return c.fail("请填写 1 至 2048 行文稿，每行至少留 1 毫秒");
        const step = (end - start) / f(count);
        const lines = c.array() orelse return null;
        for (0..count) |i| c.append(lines, cue(c, start + f(i) * step, if (i + 1 == count) end else start + f(i + 1) * step, c.at(rows, i)) orelse return null);
        return replace(c, v, lines);
    }
    if (ct.equal(name, "exportSRT")) return srt.save(c, v, cues);
    if (ct.equal(name, "importSRT")) {
        const bytes = c.data(c.asset(@intFromFloat(c.number(args, "asset")))) orelse return c.fail("无法读取 SRT 素材");
        return replace(c, v, (try srt.parse(c, bytes)) orelse return null);
    }
    if (ct.equal(name, "suggest")) return alignment.suggest(c, v, args);
    if (ct.equal(name, "accept")) return accept(c, v, cues);
    if (ct.equal(name, "reject")) return replace(c, v, cues);
    if (ct.equal(name, "move")) return shift.action(c, v, args, .relative);
    if (ct.equal(name, "align")) return shift.action(c, v, args, .seconds);
    if (ct.equal(name, "alignBeat")) return shift.action(c, v, args, .beat);
    const i = c.index(cues, c.get(args, "cue")) orelse return c.fail("请选择已有字幕");
    const old = c.at(cues, i);
    const start = c.number(old, "start");
    const end = c.number(old, "end");
    const row = c.clone(old) orelse return null;
    const lines = c.array() orelse return null;
    for (0..i) |k| c.append(lines, c.at(cues, k));
    const s = text(c, old);
    c.put(row, "words", c.array() orelse return null);
    var next = i + 1;
    if (ct.equal(name, "split")) {
        const at = c.number(args, "at");
        if (at <= start or at >= end) return c.fail("切点应位于本句时间内");
        const pos = graphics.boundary(s, @intFromFloat(c.number(args, "offset"))) orelse return c.fail("拆句后需保留文字");
        if (pos >= s.len) return c.fail("拆句后需保留文字");
        const left = try c.allocator().dupeSentinel(u8, std.mem.trim(u8, s[0..pos], "\n"), 0);
        defer c.allocator().free(left);
        const right = try c.allocator().dupeSentinel(u8, std.mem.trim(u8, s[pos..], "\n"), 0);
        defer c.allocator().free(right);
        _ = c.putNumber(row, "end", at);
        _ = c.putText(row, "text", left);
        c.append(lines, row);
        c.append(lines, cue(c, at, end, c.str(right)) orelse return null);
    } else if (ct.equal(name, "merge")) {
        if (next >= c.count(cues)) return c.fail("本句后面没有字幕");
        const other = c.at(cues, next);
        next += 1;
        c.put(row, "end", c.get(other, "end"));
        const joined = try std.fmt.allocPrintSentinel(c.allocator(), "{s}{s}", .{ s, text(c, other) }, 0);
        defer c.allocator().free(joined);
        _ = c.putText(row, "text", joined);
        c.append(lines, row);
    } else return c.fail("未知字幕动作");
    for (next..c.count(cues)) |k| c.append(lines, c.at(cues, k));
    const result = c.clone(v) orelse return null;
    c.put(result, "cues", lines);
    if (!shift.retire(c, v, result, i, next)) return null;
    return result;
}
export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c = Call{ .raw = raw };
    return action(c, name, v, args) catch c.fail("内存不足");
}
export fn ct_render(raw: *ct.CT, v: V) V {
    return caption.paint(.{ .raw = raw }, v);
}
