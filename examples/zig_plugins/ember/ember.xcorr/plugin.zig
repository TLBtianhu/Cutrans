// The two signals overlap at x[i] and y[i + lag]. Compute Pearson's r
// separately in every overlap, rejecting a constant window with sentinel 2.
fn pearson(x: [*]const f64, y: [*]const f64, n: usize) f64 {
    var sx: f64 = 0;
    var sy: f64 = 0;
    // Subtract the first sample before summing to reduce cancellation and
    // preserve exactly zero variance for repeated decimal samples.
    for (0..n) |i| {
        sx += x[i] - x[0];
        sy += y[i] - y[0];
    }
    const count: f64 = @floatFromInt(n);
    const mx = sx / count;
    const my = sy / count;
    var xx: f64 = 0;
    var yy: f64 = 0;
    var xy: f64 = 0;
    for (0..n) |i| {
        const dx = (x[i] - x[0]) - mx;
        const dy = (y[i] - y[0]) - my;
        xx += dx * dx;
        yy += dy * dy;
        xy += dx * dy;
    }
    if (xx == 0 or yy == 0) return 2;
    return @max(-1.0, @min(1.0, xy / (@sqrt(xx) * @sqrt(yy))));
}

// x and y each borrow n finite samples with |sample| <= 32768.
// curve borrows 2 * radius + 1 disjoint, writable f64 slots. Return the
// index of the strongest absolute correlation, or -1 for no valid overlap.
export fn ember_xcorr(x: [*]const f64, y: [*]const f64, n: u64, radius: u32, curve: [*]f64) i32 {
    if (n < 8 or n > 512 or radius > n / 2) return -1;
    var best: i32 = -1;
    var strength: f64 = -1;
    var distance: usize = n;
    for (0..2 * radius + 1) |index| {
        const lag = @as(i64, @intCast(index)) - radius;
        const d = @abs(lag);
        const r = if (lag < 0) pearson(x + d, y, n - d) else pearson(x, y + d, n - d);
        curve[index] = r;
        if (r == 2) continue;
        const magnitude = @abs(r);
        if (magnitude > strength + 1e-12 or (@abs(magnitude - strength) <= 1e-12 and d < distance)) {
            strength = magnitude;
            distance = d;
            best = @intCast(index);
        }
    }
    return best;
}
