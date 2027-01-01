//! The same exact Stream as prerender33. Two absolute 30 Hz clocks, no
//! process queries, file writes, logging or image digests inside either.
const std = @import("std");
const host = @import("session");
const j = host.j;
const now = host.playback.now;
const sec = std.time.ns_per_s;
const Row = struct { issued: u64, delivered: u64, target: u64, deadline: u64 };
const probes = [_]usize{ 0, 36, 60, 119 };

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    const io = init.io;
    var s = try host.Session.init(io, a, try host.paths.profile(init), try host.paths.runtime(init));
    defer s.deinit();
    var detail: ?j.S = null;
    const space = try j.str(try s.call(a, "open", try j.obj(a, .{ .environment = j.string("video") }), &detail), "space");
    var stream: host.frame_stream.Stream = .{};
    defer stream.deinit();
    stream.config.prefetch = j.eq(args[1], "predict");
    stream.config.budget = if (j.eq(args[1], "demand")) 0 else 64 * 1024 * 1024;
    var input = host.frame_stream.Input{ .id = try std.fmt.parseInt(i64, args[2], 10), .t = 0, .width = 3840, .height = 2160, .mode = .playing, .step = 1.0 / 30.0 };
    var shown: ?host.media.Image = null;
    defer if (shown) |*image| image.release();
    var captured: [probes.len]?host.media.Image = @splat(null);
    defer for (&captured) |*p| if (p.*) |*image| image.release();
    var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer arena.deinit();
    var timing: [120]Row = undefined;
    var starts: [2]u64 = undefined;
    // Reset accumulated lateness once after second two. Keep the same
    // decoder and playback stream, and never repeat or skip input frames.
    for (0..2) |phase| {
        const start = now(io);
        starts[phase] = start;
        for (0..60) |i| {
            const tick = phase * 60 + i;
            input.t = @as(f64, @floatFromInt(tick)) / 30;
            const target = start + i * sec / 30;
            const stamp = now(io);
            if (stamp < target) try std.Io.sleep(io, .fromNanoseconds(target - stamp), .awake);
            const issued = now(io);
            while (true) {
                _ = arena.reset(.retain_capacity);
                if (try stream.update(arena.allocator(), &s, space, null, input, null)) |frame| {
                    if (shown) |*old| old.release();
                    shown = frame.image;
                    stream.presented();
                    const done = now(io);
                    if (frame.t != input.t or frame.image.rgba.len != 3840 * 2160 * 4) return error.WrongSample;
                    timing[tick] = .{ .issued = issued, .delivered = done, .target = target, .deadline = start + (i + 1) * sec / 30 };
                    for (probes, 0..) |index, k| {
                        if (index == tick) captured[k] = frame.image.retain();
                    }
                    break;
                }
                if (now(io) - issued > 5 * sec) return error.Timeout;
                try std.Io.sleep(io, .fromNanoseconds(50_000), .awake);
            }
        }
    }
    const counts = stream.stats();
    var digests: [probes.len]j.S = undefined;
    for (captured, 0..) |p, k| {
        var digest: [32]u8 = undefined;
        std.crypto.hash.sha2.Sha256.hash(p.?.rgba, &digest, .{});
        digests[k] = try a.dupe(u8, &std.fmt.bytesToHex(digest, .lower));
    }
    try std.Io.File.stdout().writeStreamingAll(io, try std.json.Stringify.valueAlloc(a, .{
        .rows = timing,
        .starts = starts,
        .probes = probes,
        .digests = digests,
        .counters = counts,
    }, .{}));
}
