export fn portable_gain(x: [*]f32, n: u64, gain: f32) void {
    for (x[0..n]) |*v| v.* *= gain;
}

export fn portable_scale(index: i32, scale: f64) f64 {
    return @sqrt(@as(f64, @floatFromInt(index)) * scale);
}
