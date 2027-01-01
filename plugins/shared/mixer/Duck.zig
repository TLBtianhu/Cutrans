const a = @import("cutrans").audio;
pub const Settings = extern struct { depth: f64, threshold: f64, attack: f64, release: f64 };
pub extern fn ct_duck_gain(peak: f64, threshold: f64, ratio: f64) f64;
pub extern fn ct_duck_history(settings: Settings, rate: u32, history: *u32) i32;
pub extern fn ct_duck_envelope(settings: Settings, side: a.PCM, target: a.Window, gain: [*]f32) i32;
