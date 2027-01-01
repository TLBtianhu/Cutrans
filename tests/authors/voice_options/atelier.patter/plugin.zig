const std = @import("std");
const ct = @import("cutrans");
const Say = ct.Function("ct.speech.synthesis", "ct_synthesize", fn (*ct.CT, ct.Value, ct.Value) callconv(.c) ct.Value);

comptime {
    Say.implement(&synthesize);
}

extern fn fopen(filename: ct.String, mode: ct.String) ?*anyopaque;
extern fn fread(dest: [*]u8, size: usize, count: usize, stream: *anyopaque) usize;
extern fn ferror(stream: *anyopaque) c_int;
extern fn fclose(stream: *anyopaque) c_int;

// 两种资源各存一个字节，合法值是 1 到 9。只读已选择的对象。
fn parameter(c: ct.Call, key: ct.String, fallback: usize) ?usize {
    if (key[0] == 0) return fallback;
    const path = c.file(key, "") orelse return null;
    const stream = fopen(path, "rb") orelse return null;
    defer _ = fclose(stream);
    var data: [2]u8 = undefined;
    if (fread(&data, 1, data.len, stream) != 1 or ferror(stream) != 0) return null;
    if (data[0] < 1 or data[0] > 9) return null;
    return data[0];
}

fn synthesize(raw: *ct.CT, request: ct.Value, options: ct.Value) callconv(.c) ct.Value {
    const c = ct.Call{ .raw = raw };
    const text = c.slice(c.get(request, "text")) orelse return c.fail("缺少台词");
    const ms: usize = @intFromFloat(c.number(options, "syllableMs"));
    const grain = c.text(c.get(options, "grain")) orelse return c.fail("缺少音色字段");
    const gate = c.text(c.get(options, "gate")) orelse return c.fail("缺少收声字段");
    const color = parameter(c, grain, 4) orelse return c.fail("无法读取有效的音色参数");
    const length = parameter(c, gate, 8) orelse return c.fail("无法读取有效的收声参数");

    // 协议保证非空 UTF-8。每个码点分配一个含短暂静音的时隙。
    var count: usize = 0;
    for (text) |b| {
        if (b & 0xc0 != 0x80) count += 1;
    }
    if (count == 0 or count > 1000 or ms < 40 or ms > 300) return c.fail("台词或字长超出范围");
    const slot = ms * 16;
    const sounding = slot * length / 10;
    const pcm = c.buffer(count * slot * 2) orelse return null;
    @memset(pcm.bytes, 0);

    var start: usize = 0;
    var symbol: usize = 0;
    for (text, 0..) |b, i| {
        symbol = symbol * 256 + b;
        if (i + 1 < text.len and text[i + 1] & 0xc0 == 0x80) continue;
        if (c.cancelled()) return c.fail("拟声已取消");
        const period = 46 + symbol % 59;
        const width = period * color / 10;
        const peak = 2100 + symbol % 1093;
        for (0..sounding) |j| {
            const fade = @min(64, j, sounding - 1 - j);
            const amp: i16 = @intCast(peak * fade / 64);
            const sample: i16 = if (j % period < width) amp else -amp;
            std.mem.writeInt(i16, pcm.bytes[(start + j) * 2 ..][0..2], sample, .little);
        }
        symbol = 0;
        start += slot;
    }
    var log: [640]u8 = undefined;
    const recipe = std.fmt.bufPrint(&log, "atelier.patter v1 ms={d} grain={s}({d}) gate={s}({d})\x00", .{
        ms, std.mem.span(grain), color, std.mem.span(gate), length,
    }) catch return c.fail("生成记录太长");
    const out = c.object() orelse return null;
    c.put(out, "pcm", pcm.value);
    if (!c.putNumber(out, "rate", 16000) or !c.putText(out, "recipe", @ptrCast(recipe.ptr))) return null;
    return out;
}
