//! A fall in level can be music, a fade or the room. Estimate only the
//! slope of a sustained, nearly straight fall in log energy. Never close
//! the loop on the suppressor or claim to have measured a room impulse.
const std = @import("std");
const d = @import("core.zig");
const fp = d.fp;
const cells = 80;
const expiry = 800;

pub const Estimate = struct {
    rt60_s: f64,
    observed_ms: f64,
    fall_db: f64,
    r_squared: f64,
    age_ms: f64,
};
pub const Probe = struct {
    sums: d.Pair = d.zero,
    count: usize = 0,
    recent: [cells]f64 = undefined,
    pos: usize = 0,
    length: usize = 0,
    best: f64 = 0,
    channel: f64 = 0,
    estimate: ?Estimate = null,

    /// Called once per analysis hop on the selected input before processing.
    /// Accumulate ~10 ms cells without assuming a hop or block duration.
    pub fn push(p: *Probe, in: []const d.Pair, sr: f64, channel: f64) void {
        if (channel != p.channel) p.* = .{ .channel = channel };
        const span = d.index(@round(sr * 0.01));
        var from: usize = 0;
        while (from < in.len) {
            const length = @min(in.len - from, span - p.count);
            for (in[from..][0..length]) |x| p.sums += x * x;
            from += length;
            p.count += length;
            if (p.count == span) {
                const level = (p.sums[0] + p.sums[1]) / (2 * fp(span));
                p.count = 0;
                p.sums = d.zero;
                p.step(0.5 * d.db(level), fp(span) / sr);
            }
        }
    }

    fn step(p: *Probe, db: f64, dt: f64) void {
        if (p.estimate) |*o| {
            o.age_ms += dt * 1000;
            p.best *= 0.996;
            if (o.age_ms >= expiry * 10) {
                p.best = 0;
                p.estimate = null;
            }
        }
        // An edit to silence or a pause at the quantization floor is not
        // evidence of a short decay. A new take starts a fresh sequence.
        if (db < -91 or !std.math.isFinite(db)) {
            p.length = 0;
            return;
        }
        p.recent[p.pos] = db;
        p.pos = (p.pos + 1) % cells;
        p.length = @min(cells, p.length + 1);
        if (p.length < 12) return;
        var previous = db;
        var sum: f64 = 0;
        var square: f64 = 0;
        var cross: f64 = 0;
        var worst: f64 = 0;
        // Look backwards so the first n points all end at the newest cell.
        // Test nested stretches with running sums, bounded by cells * 100/s.
        for (1..p.length) |i| {
            const old = p.recent[(p.pos + cells - 1 - i) % cells];
            const delta = old - previous;
            if (delta > 8 or delta < -4.5) break;
            worst = @max(worst, delta);
            previous = old;
            const y = old - db;
            sum += y;
            square += y * y;
            const k = fp(i);
            cross += k * y;
            if (i < 11 or y < 13) continue;
            const count = k + 1;
            const xx = count * k * (k + 2) / 12;
            const yy = square - sum * sum / count;
            const xy = cross - sum * k * 0.5;
            if (yy <= 0 or xy <= 0) continue;
            const slope = xy / xx;
            const r2 = @min(1.0, xy * xy / (xx * yy));
            const rt = dt * 60 / slope;
            if (r2 < 0.96 or rt < 0.115 or rt > 2.45 or worst > 4.3 + slope) continue;
            if (@abs(y - k * slope) > 2.8) continue;
            const score = @min(44.0, k * slope) * r2 * r2 * @min(1.0, count / 18);
            if (score > p.best) {
                p.best = score;
                p.estimate = .{ .rt60_s = std.math.clamp(rt, 0.12, 2.4), .observed_ms = k * dt * 1000, .fall_db = y, .r_squared = r2, .age_ms = 0 };
            }
        }
    }
};

test "Decay slope comes from delivered audio, accepts diffuse falls and forgets old readings" {
    const exp = std.testing.expect;
    var rnd = std.Random.DefaultPrng.init(670);
    for ([_]f64{ 8000, 44100, 48000, 88200, 192000, 384000 }) |rate| {
        for ([_]f64{ 0.12, 0.36, 0.58, 1.43, 2.4 }) |time| {
            var p = Probe{};
            var block: [512]d.Pair = undefined;
            var i: usize = 0;
            while (i < d.index(rate * (0.17 + @min(time * 0.92 + 0.05, 0.91)))) {
                const n = 1 + (i + 17) % 512;
                for (block[0..n]) |*x| {
                    const u = fp(i) / rate;
                    const shape = if (u < 0.17) @as(f64, 0.44) else 0.16 * d.lin(-60 * (u - 0.17) / time);
                    const a = rnd.random().float(f32) * 2 - 1;
                    const b = rnd.random().float(f32) * 2 - 1;
                    x.* = d.Pair{ a, b } * d.both(shape);
                    i += 1;
                }
                p.push(block[0..n], rate, 0);
            }
            const result = p.estimate orelse {
                std.debug.print("No fit for {d} s at {d} Hz\n", .{ time, rate });
                return error.NoFit;
            };
            try exp(@abs(result.rt60_s / time - 1) < 0.065);
            try exp(result.fall_db >= 13 and result.r_squared >= 0.96);
            for (0..801) |_| p.step(-120, 0.01);
            try exp(p.estimate == null);
        }
    }
}

test "No decay for long notes, gates, short pauses, noise floors or changed channel" {
    var p = Probe{};
    for (0..500) |i| p.step(if (i % 50 < 22) -16.0 else if (i % 50 < 30) -17 - fp(i % 50 - 22) * 3 else -93, 0.01);
    try std.testing.expect(p.estimate == null);
    for (0..100) |i| p.step(if (i < 50) -18 else -50, 0.01);
    try std.testing.expect(p.estimate == null);
    for (0..28) |i| p.step(-20 - fp(i), 0.01);
    try std.testing.expect(p.estimate != null);
    p.push(&.{d.zero}, 48000, 1);
    try std.testing.expect(p.estimate == null);
}
