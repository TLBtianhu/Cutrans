//! Sound processors as a library. An effect package names one of them and
//! links only the code that one needs.
const ct = @import("cutrans");
const Effect = @import("effect.zig").Effect;
const CT = *ct.CT;
const V = ct.Value;

// The packer needs plain exported functions, so the list is written out.
export fn ct_sound_utility(c: CT, v: V) V {
    return Effect(.utility).render(c, v);
}
export fn ct_sound_equalizer(c: CT, v: V) V {
    return Effect(.equalizer).render(c, v);
}
export fn ct_sound_dynamic(c: CT, v: V) V {
    return Effect(.dynamic).render(c, v);
}
export fn ct_sound_compressor(c: CT, v: V) V {
    return Effect(.compressor).render(c, v);
}
export fn ct_sound_gate(c: CT, v: V) V {
    return Effect(.gate).render(c, v);
}
export fn ct_sound_deess(c: CT, v: V) V {
    return Effect(.deess).render(c, v);
}
export fn ct_sound_punch(c: CT, v: V) V {
    return Effect(.punch).render(c, v);
}
export fn ct_sound_multiband(c: CT, v: V) V {
    return Effect(.multiband).render(c, v);
}
export fn ct_sound_ducker(c: CT, v: V) V {
    return Effect(.ducker).render(c, v);
}
export fn ct_sound_rider(c: CT, v: V) V {
    return Effect(.rider).render(c, v);
}
export fn ct_sound_drive(c: CT, v: V) V {
    return Effect(.drive).render(c, v);
}
export fn ct_sound_clip(c: CT, v: V) V {
    return Effect(.clip).render(c, v);
}
export fn ct_sound_harmonics(c: CT, v: V) V {
    return Effect(.harmonics).render(c, v);
}
export fn ct_sound_field(c: CT, v: V) V {
    return Effect(.field).render(c, v);
}
export fn ct_sound_room(c: CT, v: V) V {
    return Effect(.room).render(c, v);
}
export fn ct_sound_echo(c: CT, v: V) V {
    return Effect(.echo).render(c, v);
}
export fn ct_sound_chorus(c: CT, v: V) V {
    return Effect(.chorus).render(c, v);
}
export fn ct_sound_phaser(c: CT, v: V) V {
    return Effect(.phaser).render(c, v);
}
export fn ct_sound_motion(c: CT, v: V) V {
    return Effect(.motion).render(c, v);
}
export fn ct_sound_doubler(c: CT, v: V) V {
    return Effect(.doubler).render(c, v);
}
export fn ct_sound_limiter(c: CT, v: V) V {
    return Effect(.limiter).render(c, v);
}
export fn ct_sound_cleanup(c: CT, v: V) V {
    return Effect(.cleanup).render(c, v);
}
export fn ct_sound_pitch(c: CT, v: V) V {
    return Effect(.pitch).render(c, v);
}
export fn ct_sound_contour(c: CT, v: V) V {
    return Effect(.contour).render(c, v);
}
export fn ct_sound_hum(c: CT, v: V) V {
    return Effect(.hum).render(c, v);
}
export fn ct_sound_plosive(c: CT, v: V) V {
    return Effect(.plosive).render(c, v);
}
export fn ct_sound_prism(c: CT, v: V) V {
    return Effect(.prism).render(c, v);
}
export fn ct_sound_plate(c: CT, v: V) V {
    return Effect(.plate).render(c, v);
}
export fn ct_sound_carve(c: CT, v: V) V {
    return Effect(.carve).render(c, v);
}
export fn ct_sound_align(c: CT, v: V) V {
    return Effect(.@"align").render(c, v);
}
export fn ct_sound_silk(c: CT, v: V) V {
    return Effect(.silk).render(c, v);
}
export fn ct_sound_near(c: CT, v: V) V {
    return Effect(.near).render(c, v);
}
export fn ct_sound_formant(c: CT, v: V) V {
    return Effect(.formant).render(c, v);
}
