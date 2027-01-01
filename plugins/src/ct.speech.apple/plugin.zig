//! The operating system owns the voice catalogue. Copy the samples and the
//! identifier into this call before releasing the native take.
const std = @import("std");
const ct = @import("cutrans");
const speech = @import("speech");
const apple = @import("platform/apple.zig");

comptime {
    speech.Synthesize.implement(&synthesize);
}

fn synthesize(raw: *ct.CT, request: ct.Value, options: ct.Value) callconv(.c) ct.Value {
    const c = ct.Call{ .raw = raw };
    const line = c.text(c.get(request, "text")) orelse return c.fail("缺少台词");
    const language = c.text(c.get(request, "language")) orelse "";
    const voice = c.text(c.get(options, "voice")) orelse "";
    const pitch = c.number(options, "pitch");
    const speed = c.number(options, "speed");
    const progress = apple.Progress{
        .call = c,
        .fraction = c.number(request, "from"),
        .message = "正在用 Mac 系统音色生成配音",
    };
    if (c.cancelled()) return c.fail("已取消生成配音");
    var take: apple.Take = .{};
    defer take.deinit();
    if (apple.speak(language, voice, line, pitch, speed, &progress, &take)) |failure| {
        return c.fail(if (failure[0] != 0) failure else "找不到匹配的本机音色，请检查台词语言和音色名");
    }
    if (c.cancelled()) return c.fail("已取消生成配音");
    var arena = std.heap.ArenaAllocator.init(c.allocator());
    defer arena.deinit();
    const a = arena.allocator();
    const recipe = std.json.Stringify.valueAlloc(a, .{
        .provider = "ct.speech.apple",
        .language = std.mem.span(language),
        .text = std.mem.span(line),
        .voice = std.mem.span(take.identifier),
        .name = std.mem.span(take.name),
        .pitch = pitch,
        .speed = speed,
    }, .{}) catch return c.fail("无法记录系统音色");
    const pcm = c.buffer(take.size) orelse return null;
    @memcpy(pcm.bytes, take.samples[0..take.size]);
    const result = c.object() orelse return null;
    c.put(result, "pcm", pcm.value);
    if (!c.putNumber(result, "rate", 22050) or
        !c.putText(result, "recipe", a.dupeSentinel(u8, recipe, 0) catch return c.fail("内存不足"))) return null;
    return result;
}
