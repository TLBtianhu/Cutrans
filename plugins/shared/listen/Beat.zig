const ct = @import("cutrans");
const V = ct.Value;
const Call = ct.Call;

pub const Clock = struct {
    first: f64,
    lead: f64,
    whole: f64,
    bpm: f64,
    pub fn read(c: Call, v: V) Clock {
        const bpm = c.number(v, "bpm");
        const first = c.number(v, "first");
        if (first < 0.005) return .{ .bpm = bpm, .first = 0, .lead = bpm, .whole = 0 };
        const whole = @max(1, @round(first * bpm / 60));
        return .{ .bpm = bpm, .first = first, .lead = whole * 60 / first, .whole = whole };
    }
    pub fn beat(k: Clock, t: f64) f64 {
        return if (t < k.first) t * k.lead / 60 else k.whole + (t - k.first) * k.bpm / 60;
    }
    pub fn time(k: Clock, x: f64) f64 {
        return if (x < k.whole) x * 60 / k.lead else k.first + (x - k.whole) * 60 / k.bpm;
    }
};
