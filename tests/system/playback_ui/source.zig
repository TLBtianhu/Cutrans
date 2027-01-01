//! A recording Session for deterministic UI tests. Synthetic, never played.
const std = @import("std");
const host = @import("host");
pub const j = host.j;
pub const media = host.media;
pub const frames_api = host.frames_api;
pub const playback = host.playback;
pub const demand = host.demand;
pub const ObservationScheduler = host.ObservationScheduler;
pub const suspension = host.suspension;
pub const ReadStamp = host.ReadStamp;

pub const Session = struct {
    reads: usize = 0,
    first: f64 = 0,
    mono: bool = false,
    silence: bool = false,

    pub fn raw(self: *Session, a: j.A, args: j.V, _: *?j.S, out: *media.Raw) !j.V {
        const req = try j.field(args, "request");
        const start = (try j.field(req, "t")).float;
        const n: u32 = @intCast((try j.field(req, "frames")).integer);
        const rate: u32 = @intCast((try j.field(req, "rate")).integer);
        if (n != 12000 or rate != 48000) return error.WrongWindow;
        if (self.reads == 0) self.first = start;
        self.reads += 1;
        self.mono = j.get(args, "player") != null;
        const channels: u16 = if (self.mono) 1 else 2;
        const bytes = try a.alloc(u8, n * channels * 4);
        for (0..n) |i| {
            const t = start + @as(f64, @floatFromInt(i)) / 48000;
            for (0..channels) |ch| {
                const phase = t * std.math.pi * @as(f64, if (ch == 0) 1.5 else 1.25);
                const gain = if (self.silence) 0 else @abs(@sin(phase) * @cos(phase * 3.5)) * 0.5;
                const sample: f32 = @floatCast(gain * @sin(t * 960 * std.math.pi));
                const offset = (i * channels + ch) * 4;
                std.mem.writeInt(u32, bytes[offset..][0..4], @bitCast(sample), .little);
            }
        }
        out.audio = .{ .rate = rate, .frames = n, .channels = channels, .latency = 0, .pcm = bytes };
        return j.empty;
    }
};
