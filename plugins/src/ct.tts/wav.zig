//! A committed take is mono PCM16. Playback reads only persisted clips and
//! never reopens the recorded recipe, reference sample or speech model.
const std = @import("std");
const ct = @import("cutrans");
const Call = ct.Call;
const V = ct.Value;
const max_seconds = 600;
fn f(n: anytype) f64 {
    return @floatFromInt(n);
}

pub fn wrap(c: Call, take: V) V {
    const rate_value = c.get(take, "rate");
    const hz = c.scalar(rate_value);
    if (c.kind(rate_value) != ct.abi.CT_NUMBER or !std.math.isFinite(hz) or
        hz < 8000 or hz > 192000 or @trunc(hz) != hz) return c.fail("发声插件返回的采样率须为 8000 到 192000 Hz 的整数");
    const rate: u32 = @intFromFloat(hz);
    const pcm = c.get(take, "pcm");
    if (c.kind(pcm) != ct.abi.CT_BYTES) return c.fail("发声插件须返回 PCM 字节缓冲");
    const bytes = c.data(pcm) orelse return c.fail("发声插件未返回音频数据");
    if (bytes.len == 0 or bytes.len % 2 != 0 or bytes.len / 2 > max_seconds * rate)
        return c.fail("发声插件须返回非空且不超过 600 秒的单声道 PCM16 数据");
    const n: u32 = @intCast(bytes.len);
    const buf = c.buffer(44 + n) orelse return null;
    const header = [_]u32{ 0x46464952, n + 36, 0x45564157, 0x20746d66, 16, 0x00010001, rate, 2 * rate, 0x00100002, 0x61746164, n };
    @memcpy(buf.bytes[0..44], std.mem.asBytes(&header));
    @memcpy(buf.bytes[44..], bytes);
    return buf.value;
}
pub fn arrange(c: Call, v: V, args: V) V {
    const input = c.get(v, "segments");
    const next = c.clone(v) orelse return null;
    const rows = c.clone(input) orelse return null;
    var at = c.number(args, "start");
    for (0..c.count(input)) |i| {
        const old = c.at(input, i);
        const id: u64 = @intFromFloat(c.number(old, "asset"));
        if (id == 0) return c.fail("请先生成全部配音，再依次排开");
        const bytes = c.data(c.asset(id)) orelse return c.fail("有一段配音素材不是 WAV");
        if (bytes.len < 46) return c.fail("有一段配音素材不是 WAV");
        const speed = std.mem.readInt(u32, bytes[28..32], .little);
        if (speed == 0) return c.fail("有一段配音素材不是 WAV");
        const length = f(bytes.len - 44) / f(speed);
        const cut = c.number(old, "duration");
        const row = c.clone(old) orelse return null;
        _ = c.putNumber(row, "start", @round(at * 1000) / 1000);
        c.set(rows, i, row);
        at += (if (cut > 0) @min(length, cut) else length) + c.number(args, "gap");
    }
    c.put(next, "segments", rows);
    return next;
}
// A frame → seconds → frame round trip may move by one double step.
fn position(seconds: f64, rate: f64) f64 {
    const p = seconds * rate;
    const frame = @round(p);
    const exact = frame / rate;
    return if (seconds == exact or seconds == std.math.nextAfter(f64, exact, seconds)) frame else p;
}
pub fn render(c: Call, v: V) V {
    const w = ct.audio.window(c, c.request()) orelse return c.fail("配音采样窗口无效");
    const out = c.buffer(ct.audio.size(w.frames, 1)) orelse return c.fail("分配配音采样缓冲失败");
    const mix = std.mem.bytesAsSlice(f32, out.bytes);
    const first = f(w.first);
    const rate = f(w.rate);
    const query = c.object() orelse return null;
    _ = c.putText(query, "field", "start");
    _ = c.putNumber(query, "from", (first - max_seconds * rate) / rate);
    _ = c.putNumber(query, "until", f(w.first + w.frames) / rate);
    const keys = c.selectKeys("/segments", query) orelse return null;
    const segments = c.get(v, "segments");
    for (0..c.count(keys)) |i| {
        const key = c.text(c.at(keys, i)) orelse return c.fail("配音片段缺少行键");
        if (key[0] == 0) return c.fail("配音片段缺少行键");
        const seg = c.byKey(segments, key) orelse return c.fail("找不到入选的配音片段");
        const start = position(c.number(seg, "start"), rate);
        if (f(w.first + w.frames) <= start or first - start >= max_seconds * rate) continue;
        const duration = position(c.number(seg, "duration"), rate);
        if (duration != 0 and first - start >= duration) continue;
        const gain: f32 = @floatCast(c.number(seg, "gain"));
        if (gain == 0) continue;
        const id: u64 = @intFromFloat(c.number(seg, "asset"));
        if (id == 0) continue;
        const bytes = c.data(c.asset(id) orelse return null) orelse return c.fail("配音素材缺少 WAV 数据");
        if (bytes.len < 46 or bytes.len % 2 != 0) return c.fail("配音素材缺少 WAV 数据");
        const h = std.mem.bytesAsSlice(u32, bytes[0..44]);
        if (h[0] != 0x46464952 or h[1] != bytes.len - 8 or h[2] != 0x45564157 or h[3] != 0x20746d66 or h[4] != 16 or h[5] != 0x00010001 or
            h[6] < 8000 or h[6] > 192000 or h[7] != 2 * h[6] or h[8] != 0x00100002 or h[9] != 0x61746164 or h[10] != bytes.len - 44 or h[10] > max_seconds * 2 * h[6])
            return c.fail("请选择不超过 600 秒的单声道 PCM16 WAV");
        const samples = std.mem.bytesAsSlice(i16, bytes[44..]);
        for (mix, 0..) |*dest, j| {
            const offset = first + f(j) - start;
            if (offset < 0) continue;
            const x = offset * f(h[6]) / rate;
            if (x >= f(samples.len) or (duration != 0 and offset >= duration)) break;
            const a: usize = @intFromFloat(x);
            const left = f(samples[a]);
            const right = if (a + 1 < samples.len) f(samples[a + 1]) else 0;
            dest.* = @floatCast(dest.* + (left + (right - left) * (x - f(a))) * gain / 32768);
        }
    }
    for (mix) |*sample| sample.* = std.math.clamp(sample.*, -1, 1);
    return ct.audio.value(c, out.value, 1, 0) orelse c.fail("创建配音投影失败");
}
