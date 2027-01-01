//! The processor and its response plot must interpret each control identically.
const std = @import("std");
const ct = @import("cutrans");
const signal = @import("signal.zig");
pub const core = signal.core;
pub const heap = signal.heap;
pub const book = @import("dsp/catalog.zig");
pub const engines = @import("dsp/engine.zig");
pub const warmth = @import("dsp/warmth.zig");

pub fn read(comptime id: book.Id, c: ct.Call, values: ct.Value) book.Values {
    const spec = comptime book.spec(id);
    var v = spec.defaults();
    inline for (spec.controls, 0..) |control, i| {
        const x = c.get(values, control.key);
        if (control.choices.len == 0) v[i] = c.scalar(x) else if (c.text(x)) |text| {
            var it = std.mem.splitScalar(u8, control.choices, '|');
            var n: f64 = 0;
            while (it.next()) |choice| : (n += 1) if (ct.equal(text, choice)) {
                v[i] = n;
            };
        }
    }
    return v;
}

pub fn tempo(c: ct.Call, values: ct.Value) f64 {
    const bpm = c.number(values, "bpm");
    return if (bpm > 0) bpm else 120;
}
