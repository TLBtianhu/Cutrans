//! A line of dialogue and the selected provider's options produce one take.
//! See the public Speech.md for the request, mono PCM16 and recipe fields.
const ct = @import("cutrans");

pub const Synthesize = ct.Function("ct.speech.synthesis", "ct_synthesize", fn (*ct.CT, ct.Value, ct.Value) callconv(.c) ct.Value);
