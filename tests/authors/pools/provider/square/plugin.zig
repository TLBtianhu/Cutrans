export fn glass_curve(input: u8) u8 {
    return @intCast((@as(u16, input) * input) / 255);
}
