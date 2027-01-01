//! A generation job edits a shallow copy of the chosen segments. Playback
//! controls never take part in synthesis or its dependency checks.
const std = @import("std");
const ct = @import("cutrans");
const speech = @import("speech");
const unicode = @import("unicode");
const apple = @import("platform/apple.zig");
const cast = @import("cast.zig");
const wav = @import("wav.zig");
const V = ct.Value;
const Call = ct.Call;
fn f(n: usize) f64 {
    return @floatFromInt(n);
}
fn synthesize(c: Call, a: std.mem.Allocator, v: V, seg: V, args: V, i: usize, count: usize, updated: V) !u64 {
    const key = c.slice(c.get(seg, "$id")) orelse "";
    if (key.len == 0) {
        _ = c.fail("配音片段缺少行键");
        return 0;
    }
    const message = try std.fmt.allocPrintSentinel(a, "正在生成第 {d} 段", .{i + 1}, 0);
    const progress = apple.Progress{ .call = c, .fraction = f(i) / f(count), .message = message };
    if (!c.progress(progress.fraction, message)) {
        _ = c.fail("已取消生成配音");
        return 0;
    }
    const text = unicode.trim(c.slice(c.get(seg, "text")) orelse "");
    if (text.len == 0 or unicode.units(text) > 1000) {
        _ = c.fail(try std.fmt.allocPrintSentinel(a, "第 {d} 段台词须在 1 到 1000 个 UTF-16 单元内", .{i + 1}, 0));
        return 0;
    }
    const line = try a.dupeSentinel(u8, text, 0);
    if (!c.matches(args, "sample", "") or !c.matches(seg, "cast", "")) return cast.perform(c, a, v, seg, args, line, i, progress.fraction, f(i + 1) / f(count), updated);
    if (!c.matches(args, "model", "") or !c.matches(args, "adapter", "")) {
        _ = c.fail("模型需要参考音色。请在本次动作中选一个，或先给片段指定声库音色。");
        return 0;
    }
    var take: apple.Take = .{};
    defer take.deinit();
    if (apple.speak(c.text(c.get(seg, "language")) orelse "", c.text(c.get(seg, "voice")) orelse "", line, c.number(seg, "pitch"), c.number(seg, "speed"), &progress, &take)) |failure| {
        _ = c.fail(if (failure[0] != 0) failure else try std.fmt.allocPrintSentinel(a, "第 {d} 段找不到匹配的本机音色，请检查语言和音色名", .{i + 1}, 0));
        return 0;
    }
    _ = c.putText(updated, "recipe", take.identifier);
    const audio = wav.create(c, 22050, take.size / 2) orelse return 0;
    @memcpy(audio.bytes[44..], take.samples[0..take.size]);
    return c.store(try std.fmt.allocPrintSentinel(a, "配音-{s}-{s}.wav", .{ std.mem.span(take.name), key }, 0), audio.value);
}
export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c = Call{ .raw = raw };
    if (ct.equal(name, "samples")) {
        var arena = std.heap.ArenaAllocator.init(c.allocator());
        defer arena.deinit();
        return cast.samples(c, arena.allocator(), v) catch c.fail("内存不足");
    }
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
        const updated = c.clone(old) orelse return null;
        const id = synthesize(c, arena.allocator(), v, old, args, i, count, updated) catch return c.fail("内存不足");
        if (id == 0) return null;
        _ = c.putNumber(updated, "asset", @floatFromInt(id));
        if (one) c.setByKey(segments, key, updated) else c.set(segments, i, updated);
    }
    c.put(next, "segments", segments);
    if (!c.progress(1, "配音已生成，可试听")) return c.fail("已取消生成配音");
    return next;
}
export fn ct_render(raw: *ct.CT, v: V) V {
    return wav.render(.{ .raw = raw }, v);
}
