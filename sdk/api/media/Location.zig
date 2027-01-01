//! Optional media mapping helpers. For an arbitrary position use Call.locationHit.
const ct = @import("../Cutrans.zig");

/// Validate the media coordinates of this ct_locate invocation.
pub fn input(c: ct.Call) ct.Value {
    return ct.abi.ct_media_position(c.raw);
}

/// Create a hit at t seconds, forwarding the optional rate and signal only.
pub fn at(c: ct.Call, t: f64) ct.Value {
    return ct.abi.ct_media_time(c.raw, t);
}

/// Resolve a frozen interval against the parent anchor or require a choice.
pub fn interval(c: ct.Call, first: f64, until: f64) ct.Value {
    return ct.abi.ct_media_interval(c.raw, first, until);
}

/// Add a transformed point when both sides use the same raster dimensions.
pub fn point(c: ct.Call, hit: ct.Value, x: f64, y: f64) bool {
    return ct.abi.ct_media_point(c.raw, hit, x, y) != 0;
}
