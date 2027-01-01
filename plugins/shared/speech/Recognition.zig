//! Mono 48 kHz PCM to caption lines. Start and returned timestamps are seconds.
//! Pass null for script to transcribe, or an array of strings to align.
//! The last two arguments delimit this recognition step in the parent job.
const ct = @import("cutrans");

pub const Lines = ct.Function("ct.speech.asr", "ct_speech_lines", fn (*ct.CT, [*]const f32, usize, f64, ct.String, c_int, c_int, c_int, ct.Value, f64, f64) callconv(.c) ct.Value);
