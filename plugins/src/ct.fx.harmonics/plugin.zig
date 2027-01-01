const ct = @import("cutrans");
const V = ct.Value;

extern fn ct_sound_harmonics(c: *ct.CT, values: V) V;

export fn ct_render(c: *ct.CT, values: V) V {
    return ct_sound_harmonics(c, values);
}
