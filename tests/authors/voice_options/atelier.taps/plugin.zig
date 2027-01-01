const std = @import("std");
const ct = @import("cutrans");
const Say = ct.Function("ct.speech.synthesis", "ct_synthesize", fn (*ct.CT, ct.Value, ct.Value) callconv(.c) ct.Value);

comptime {
    Say.implement(&synthesize);
}

// 无参数对照。每个码点产生一次快速衰减的敲击，UTF-8 末字节影响振幅。
fn synthesize(raw: *ct.CT, request: ct.Value, _: ct.Value) callconv(.c) ct.Value {
    const c = ct.Call{ .raw = raw };
    const text = c.slice(c.get(request, "text")) orelse return c.fail("缺少台词");
    var count: usize = 0;
    for (text) |b| {
        if (b & 0xc0 != 0x80) count += 1;
    }
    if (count == 0 or count > 1000) return c.fail("台词长度错误");
    const pcm = c.buffer(800 * count * 2) orelse return null;
    @memset(pcm.bytes, 0);
    var offset: usize = 0;
    for (text, 0..) |b, pos| {
        if (pos + 1 < text.len and text[pos + 1] & 0xc0 == 0x80) continue;
        if (c.cancelled()) return c.fail("敲击已取消");
        for (0..250) |j| {
            const amp: i16 = @intCast((250 - j) * (6 + b % 10));
            const x = if (j % 22 < 11) amp else -amp;
            std.mem.writeInt(i16, pcm.bytes[(offset + j) * 2 ..][0..2], x, .little);
        }
        offset += 800;
    }
    const out = c.object() orelse return null;
    c.put(out, "pcm", pcm.value);
    if (!c.putNumber(out, "rate", 16000) or !c.putText(out, "recipe", "atelier.taps v1 ms=50")) return null;
    return out;
}
