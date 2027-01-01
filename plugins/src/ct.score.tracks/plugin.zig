const ct = @import("cutrans");
const audio = ct.audio;
const location = @import("location");
extern fn ct_score_voice(*ct.CT, ct.Value, audio.Window) ct.Value;

export fn ct_locate(raw: *ct.CT, values: ct.Value) ct.Value {
    const c: ct.Call = .{ .raw = raw };
    const row = location.track(c, values) orelse return c.fail("找不到要定位的演奏轨");
    const from = ct.MediaLocation.input(c) orelse return c.fail("音频位置无效");
    return location.position(c, c.number(from, "t"), c.get(row, "$id"), null);
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c: ct.Call = .{ .raw = raw };
    const w = audio.window(c, c.request()) orelse return c.fail("音频采样范围无效");
    const voice = c.linked("ct.score.voice") orelse return null;
    const rows = c.get(values, "tracks");
    const ids = audio.tracksSelect(c, "/tracks", rows, c.get(c.request(), "trackKeys")) orelse
        return c.fail("trackKeys 必须是已存在、非空且不重复的演奏轨键");
    const tracks = c.array() orelse return c.fail("无法创建演奏轨列表");
    for (0..c.count(ids)) |i| {
        const id = c.text(c.at(ids, i)) orelse return c.fail("演奏轨缺少编号");
        const row = c.byKey(rows, id);
        const sound = ct_score_voice(voice.raw, row, w) orelse return null;
        const track = audio.trackValue(c, row, sound, "stereo") orelse return c.fail("无法创建立体声演奏轨");
        c.append(tracks, track);
    }
    return audio.multitrackValue(c, tracks, w, true) orelse c.fail("演奏轨音频无效");
}

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    const c: ct.Call = .{ .raw = raw };
    const w = audio.window(c, c.request()) orelse return c.fail("音频采样范围无效");
    return audio.multitrackMix(c, projection, w, 2) orelse c.fail("试听需要允许重加的单声道或立体声分轨");
}
