//! How long before a block its voice has to start. Long enough for what the
//! effect remembers to fall 100 dB, with a ceiling for extreme settings. Past
//! the ceiling the overlap between voices hides what is left.
const std = @import("std");
const book = @import("catalog.zig");
const d = @import("core.zig");
const Id = book.Id;
const ceiling = 12.0;

/// A one-pole smoother with this time constant in milliseconds.
fn settle(ms: f64) f64 {
    return ms * 0.0115;
}
/// A resonance at hz with quality q rings for this long.
fn ring(hz: f64, q: f64) f64 {
    return 11.5 * @max(q, 0.5) / (d.pi * @max(hz, 5));
}
/// Recirculating delay: every pass is quieter by the feedback.
fn passes(period: f64, feedback: f64) f64 {
    const g = @abs(feedback);
    return period * (if (g < 1e-5) @as(f64, 1) else 2 + @log(1e-5) / @log(@min(g, 0.97)));
}

pub fn seconds(comptime id: Id, v: *const book.Values, bpm: f64) f64 {
    const s = comptime book.spec(id);
    const at = struct {
        fn at(comptime key: []const u8, values: *const book.Values) f64 {
            return values[comptime s.find(key).?];
        }
    }.at;
    const ms = 0.001;
    const t: f64 = switch (id) {
        .utility => if (at("dc", v) == 1) ring(12, 0.707) + 0.05 else 0.05,
        .equalizer => blk: {
            var most = @max(ring(at("hp", v), 0.707), ring(at("low", v), 0.707));
            inline for (.{ "1", "2", "3", "4", "5", "6" }) |n| {
                const boost = d.lin(@abs(at("db" ++ n, v)) * 0.5);
                most = @max(most, ring(at("hz" ++ n, v), at("q" ++ n, v) * boost));
            }
            break :blk most;
        },
        .contour => blk: {
            var most = settle(@max(at("attack", v), at("release", v)));
            inline for (.{ "1", "2", "3", "4" }) |n| most = @max(most, ring(at("hz" ++ n, v), at("q" ++ n, v) * d.lin(@abs(at("db" ++ n, v)) * 0.5)));
            break :blk most;
        },
        .dynamic => settle(@max(at("attack", v), at("release", v))) + ring(at("hz", v), at("q", v)),
        .deess => settle(@max(at("attack", v), at("release", v))) + 0.05,
        .compressor => settle(@max(@max(at("attack", v), at("release", v)), at("rms", v))) + 0.2,
        .gate, .ducker => settle(@max(at("attack", v), at("release", v))) + at("hold", v) * ms + 0.2,
        .punch => settle(at("time", v)) + 0.3,
        .multiband => settle(@max(at("attack", v), at("release", v))) + ring(at("low", v), 0.707),
        .rider => settle(@max(@max(at("window", v), at("down_ms", v)), at("up_ms", v))),
        .drive => ring(12, 0.707) + 0.05,
        .clip, .harmonics => 0.1,
        .field => ring(at("mono", v), 0.707),
        .prism => ring(at("low", v), 0.707) + 0.1,
        .room => at("predelay", v) * ms + 1.7 * at("decay", v) + 0.1,
        .plate => @import("plate.zig").lead(v, bpm) + 1.7 * at("decay", v) + 0.1 + (if (at("duck", v) > 0) settle(at("release", v)) else @as(f64, 0)),
        .echo => blk: {
            const beat = book.beats[d.index(at("sync", v))];
            const period = @min(4, if (beat == 0) at("time", v) * ms else 60 * beat / @max(10, bpm));
            break :blk passes(period * 1.4, at("regen", v) * 0.01) + (if (at("duck", v) > 0) @as(f64, 2.3) else 0.1);
        },
        .chorus => passes(at("delay", v) * ms * 2, at("feedback", v) * 0.01) + 0.05,
        .phaser => passes(0.01, at("feedback", v) * 0.01) + 0.1,
        .motion => 0.02,
        .doubler => 0.3,
        .limiter => settle(at("release", v)) + 0.05,
        .cleanup => 3,
        .pitch => settle(at("speed", v)) + 0.5,
        .hum => 11.5 / (d.pi * at("bandwidth", v)),
        .plosive => settle(at("release", v)) + at("hold", v) * ms + 0.4,
        .carve, .silk => settle(@max(at("attack", v), at("release", v))) + 0.3,
        .near => settle(@max(at("attack", v), at("release", v))) + 2 * at("rt60", v) + 0.3,
        .formant => settle(at("time", v)) + 0.5,
        .@"align" => 4,
        .impulse => 6,
        .meter, .rack => 0,
    };
    return std.math.clamp(t, 0.02, ceiling);
}
