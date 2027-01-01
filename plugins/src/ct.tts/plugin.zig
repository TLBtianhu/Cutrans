//! A generation job edits a shallow copy of the chosen segments. Playback
//! controls never take part in synthesis or its dependency checks.
const std = @import("std");
const ct = @import("cutrans");
const speech = @import("speech");
const unicode = @import("unicode");
const wav = @import("wav.zig");
const V = ct.Value;
const Call = ct.Call;
fn f(n: usize) f64 {
    return @floatFromInt(n);
}
fn synthesize(c: Call, a: std.mem.Allocator, seg: V, args: V, i: usize, count: usize) !V {
    const key = c.slice(c.get(seg, "$id")) orelse "";
    if (key.len == 0) return c.fail("配音片段缺少行键");
    const message = try std.fmt.allocPrintSentinel(a, "正在生成第 {d} 段", .{i + 1}, 0);
    const from = f(i) / f(count);
    if (!c.progress(from, message)) return c.fail("已取消生成配音");
    const text = unicode.trim(c.slice(c.get(seg, "text")) orelse "");
    if (text.len == 0 or unicode.units(text) > 1000)
        return c.fail(try std.fmt.allocPrintSentinel(a, "第 {d} 段台词须在 1 到 1000 个 UTF-16 单元内", .{i + 1}, 0));
    const request = c.object() orelse return null;
    if (!c.putText(request, "text", try a.dupeSentinel(u8, text, 0)) or
        !c.putNumber(request, "from", from) or !c.putNumber(request, "to", f(i + 1) / f(count))) return null;
    c.put(request, "language", c.get(seg, "language"));
    const say = speech.Synthesize.selected(c) orelse return c.fail("所选发声插件不可用");
    const take = say.invoke(.{ request, c.get(args, "options") }) orelse return null;
    if (c.cancelled()) return c.fail("已取消生成配音");
    if (c.kind(take) != ct.abi.CT_OBJECT) return c.fail("发声插件须返回包含声音和生成记录的对象");
    const record = c.get(take, "recipe");
    const recipe = c.slice(record) orelse return c.fail("发声插件缺少生成记录");
    if (recipe.len == 0 or !std.unicode.utf8ValidateSlice(recipe)) return c.fail("生成记录须为非空 UTF-8 字符串");
    const audio = wav.wrap(c, take) orelse return null;
    const id = c.store(try std.fmt.allocPrintSentinel(a, "配音-{s}.wav", .{key}, 0), audio);
    if (id == 0) return null;
    const updated = c.clone(seg) orelse return null;
    if (!c.putNumber(updated, "asset", @floatFromInt(id))) return null;
    c.put(updated, "provider", c.get(args, "provider"));
    c.put(updated, "recipe", record);
    return updated;
}
export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c = Call{ .raw = raw };
    if (ct.equal(name, "arrange")) return wav.arrange(c, v, args);
    if (!ct.equal(name, "synthesize")) return c.fail("未知配音动作");
    const input = c.get(v, "segments");
    const key = c.text(c.get(args, "segment")) orelse "";
    const one = key[0] != 0;
    const count = if (one) 1 else c.count(input);
    if (count == 0) return c.fail("请先添加配音片段");
    const segments = c.clone(input) orelse return null;
    const next = c.clone(v) orelse return null;
    for (0..count) |i| {
        var arena = std.heap.ArenaAllocator.init(c.allocator());
        defer arena.deinit();
        const old = (if (one) c.byKey(input, key) else c.at(input, i)) orelse return c.fail("选定的配音片段已不存在");
        const updated = (synthesize(c, arena.allocator(), old, args, i, count) catch return c.fail("内存不足")) orelse return null;
        if (one) c.setByKey(segments, key, updated) else c.set(segments, i, updated);
    }
    c.put(next, "segments", segments);
    if (!c.progress(1, "配音已生成，可试听")) return c.fail("已取消生成配音");
    return next;
}
export fn ct_render(raw: *ct.CT, v: V) V {
    return wav.render(.{ .raw = raw }, v);
}
