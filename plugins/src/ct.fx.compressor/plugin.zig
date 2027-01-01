const ct = @import("cutrans");
const V = ct.Value;

extern fn ct_sound_compressor(c: *ct.CT, values: V) V;

export fn ct_render(c: *ct.CT, values: V) V {
    const sound = (ct.Call{ .raw = c }).linked("ct.sound") orelse return null;
    return ct_sound_compressor(sound.raw, values);
}
