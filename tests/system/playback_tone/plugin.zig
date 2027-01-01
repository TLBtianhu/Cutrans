//! Synthetic signal for testing callback delivery. No external assets.
const std = @import("std");
const ct = @import("cutrans");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const rate = c.number(raw.request, "rate");
    const count: usize = @intFromFloat(c.number(raw.request, "frames"));
    const first = @round(c.number(raw.request, "t") * rate);
    const gain = c.number(values, "gain");
    const pcm = c.buffer(count * 4) orelse return null;
    for (0..count) |i| {
        const t = (first + @as(f64, @floatFromInt(i))) / rate;
        // Smoothly vary the level so position and scaling are visible too.
        const envelope = 0.12 + 0.88 * @abs(@sin(1.5 * std.math.pi * t) * @cos(4.5 * std.math.pi * t));
        const sample: f32 = @floatCast(gain * envelope * @sin(2.0 * std.math.pi * 480.0 * t));
        std.mem.writeInt(u32, pcm.bytes[i * 4 ..][0..4], @bitCast(sample), .little);
    }
    const out = c.object() orelse return null;
    c.put(out, "pcm", pcm.value);
    if (!c.putNumber(out, "channels", 1) or !c.putNumber(out, "latency", 197)) return null;
    return out;
}

// Optional test player. Invert the polarity of every sample without
// changing gain, frame count or latency. A bypass has the same peak but
// cannot match the reference samples across a seek.
export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    var bytes: usize = 0;
    const data: [*]const u8 = @ptrCast(raw.data.?(c.get(projection, "pcm"), &bytes) orelse return null);
    const pcm = c.buffer(bytes) orelse return null;
    @memcpy(pcm.bytes, data[0..bytes]);
    for (0..bytes / 4) |i| pcm.bytes[i * 4 + 3] ^= 0x80;
    const out = c.clone(projection) orelse return null;
    c.put(out, "pcm", pcm.value);
    return out;
}
