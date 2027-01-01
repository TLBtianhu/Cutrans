const ct = @import("cutrans");
const audio = ct.audio;
extern fn ct_score_voice(*ct.CT, ct.Value, audio.Window) ct.Value;

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c: ct.Call = .{ .raw = raw };
    const w = audio.window(c, c.request()) orelse return c.fail("音频采样范围无效");
    const voice = c.linked("ct.score.voice") orelse return null;
    return ct_score_voice(voice.raw, values, w);
}
