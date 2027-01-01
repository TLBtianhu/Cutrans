const std = @import("std");
const ct = @import("cutrans");
const a = ct.audio;
const V = ct.Value;
const location = @import("location");
const mix = @import("track_audio");
const failure = mix.failure;

export fn ct_locate(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const row = location.track(c, values) orelse return c.fail("找不到要定位的音轨");
    const q = c.request();
    const from = ct.MediaLocation.input(c) orelse return c.fail("媒体位置无效");
    const rate = if (c.get(from, "rate") != null) c.number(from, "rate") else 48000;
    if (!a.uint(rate, std.math.maxInt(i32)) or rate == 0) return failure(c, row, "采样率或起点超出取样范围");
    const origin = mix.frame(c.number(row, "start"), rate) orelse return failure(c, row, "采样率或起点超出取样范围");
    const at = mix.frame(c.number(from, "t"), rate) orelse return failure(c, row, "游标超出取样范围");
    const back = c.number(q, "reverse") != 0;
    const local = if (back) at else mix.sourceFrame(at, origin);
    if (local < 0) return c.array();
    const target = if (back) local + origin else local;
    const w = a.Window{ .first = target, .rate = @intFromFloat(rate), .frames = 1 };
    if (!w.valid()) return failure(c, row, "目标超出取样范围");
    return location.position(c, @as(f64, @floatFromInt(target)) / rate, c.get(row, "$id"), null);
}

export fn ct_render(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const w = a.window(c, c.request()) orelse return c.fail("分轨取样时间或长度无效");
    const rows = c.get(values, "tracks");
    const ids = a.tracksSelect(c, "/tracks", rows, c.get(c.request(), "trackKeys")) orelse return c.fail("音轨键为空、重复或不存在");
    const tracks = c.array() orelse return c.fail("无法创建分轨数组");
    for (0..c.count(ids)) |i| {
        const row = c.byKey(rows, c.text(c.at(ids, i)) orelse return c.fail("音轨键为空、重复或不存在"));
        const audio = mix.trackAudio(c, row, w) orelse return null;
        c.append(tracks, a.trackValue(c, row, audio, "stereo") orelse return failure(c, row, "无法组装分轨"));
    }
    return a.multitrackValue(c, tracks, w, true) orelse c.fail("无法生成分轨投影");
}

export fn ct_play(raw: *ct.CT, projection: V) V {
    return mix.play(.{ .raw = raw }, projection);
}
