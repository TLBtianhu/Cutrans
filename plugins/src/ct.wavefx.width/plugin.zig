//! Change only the stereo pair at the start of this frame.
export fn ct_wavefx_width(pair: [*]f32, width: f64) void {
    const left: f64 = pair[0];
    const right: f64 = pair[1];
    const change = (left - right) * (0.5 * (width - 1));
    pair[0] = @floatCast(left + change);
    pair[1] = @floatCast(right - change);
}
