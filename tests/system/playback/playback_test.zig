//! Deterministic callback and PCM tests. The wall-clock companion probe
//! playback.zig exercises worker renders from an actual packaged composition.
const std = @import("std");
const host = @import("session");
const audio = host.playback;
const t = std.testing;
const Frame = audio.Frame;

fn sample(frame: i64, revision: i64) Frame {
    const value: f32 = @floatFromInt(@mod(frame, 32768) + 32768 * revision);
    return .{ value, -value };
}

fn publish(q: *audio.Queue, first: i64, revision: i64, valid_from: u64, seek: u64) !void {
    const tail = q.tail.load(.monotonic);
    if (tail - q.head.load(.acquire) == q.blocks.len) return error.Full;
    const b = q.block(tail);
    b.first = first;
    b.valid_from = valid_from;
    b.seek = seek;
    b.blend_frames = 0;
    for (&b.samples, 0..) |*pair, i| pair.* = sample(first + @as(i64, @intCast(i)), revision);
    q.tail.publish();
}

test "revision overlap is mixed at the live cursor across ring slots, without touching later hard cuts" {
    var q: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io) };
    try publish(&q, 0, 1, 0, 0);
    try publish(&q, audio.window, 1, 0, 0);
    const first = audio.window - 102;
    var before: [first]Frame = undefined;
    try consume(&q, &before, 0, 1);
    const b = q.block(2);
    b.first = first - 612; // two callbacks elapsed during rendering
    b.valid_from = 2;
    b.seek = 0;
    b.blend_frames = 0;
    for (&b.samples, 0..) |*pair, i| pair.* = sample(b.first + @as(i64, @intCast(i)), 2);
    const cut = audio.fade_frames + 2;
    b.samples[612 + cut] = .{ -1, 1 };
    try t.expect(!q.publishEdit(2, 0));
    const next = q.block(3);
    next.* = .{ .first = b.first + audio.window, .valid_from = 2, .seek = 0, .blend_frames = 0, .samples = @splat(.{ 0, 0 }) };
    try t.expect(q.publishEdit(3, 0));
    var out: [audio.fade_frames + 4]Frame = undefined;
    q.pull(out[0..37]);
    q.pull(out[37..]);
    try t.expectEqual(audio.fade_frames, q.report.first_blend_frames);
    try t.expectEqual(first, q.report.first_update_frame.?);
    for (out, 0..) |pair, i| {
        const v: f32 = @floatFromInt(first + i + 32768 + @as(usize, 128) * @min(audio.fade_frames, i + 1));
        try t.expectEqual(if (i == cut) Frame{ -1, 1 } else Frame{ v, -v }, pair);
    }
    try t.expectEqual(@as(i64, first + out.len), q.report.content_frame);
    try t.expectEqual(0, q.report.missing_frames);
}

fn consume(q: *audio.Queue, out: []Frame, first: i64, revision: i64) !void {
    q.pull(out);
    for (out, 0..) |pair, i| try t.expectEqual(sample(first + @as(i64, @intCast(i)), revision), pair);
    try t.expectEqual(first + @as(i64, @intCast(out.len)), q.position.load(.acquire));
}

test "edits keep device time, while a pending seek starts exactly at the requested sample" {
    var q: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io), .meter = true };
    var out: [401]Frame = undefined;
    try publish(&q, 0, 1, 0, 0);
    try publish(&q, audio.window, 1, 0, 0);
    try consume(&q, &out, 0, 1);
    // Producer started at frame 401. One more callback completed before
    // the replacement was ready. Do not play the first 401 new frames late.
    try consume(&q, &out, 401, 1);
    try publish(&q, 401, 2, 2, 0);
    try consume(&q, &out, 802, 2);
    try t.expectEqual(@as(?u64, 802), q.report.first_update_frame);
    try t.expect(q.report.first_update_ns.? >= q.report.first_signal_ns.?);
    try t.expect(q.report.first_callback_ns.? <= q.report.first_signal_ns.?);
    // A seek in flight must start on the requested frame, even if another
    // callback rendered while the new source was being evaluated.
    try consume(&q, &out, 1203, 2);
    try publish(&q, -12000, 2, 3, 1);
    try consume(&q, &out, -12000, 2);
    try consume(&q, &out, -11599, 2);
    try t.expectEqual(@as(u64, 6 * 401), q.report.output_frames);
    try t.expectEqual(@as(u64, 0), q.report.underruns);
}

test "two edits reuse the audible mix and a short overlap ends at the exact new value" {
    var q: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io) };
    try publish(&q, 0, 1, 0, 0);
    var initial: [audio.window - 32]Frame = undefined;
    try consume(&q, &initial, 0, 1);
    for (1..3) |step| {
        const b = q.block(step);
        b.* = .{ .first = initial.len, .valid_from = step, .seek = 0, .blend_frames = 0, .samples = @splat(.{ 0, 0 }) };
        try t.expect(q.publishEdit(step, step - 1));
        if (step == 1) {
            try t.expectEqual(32, b.blend_frames);
            try t.expectEqual(Frame{ 0, 0 }, b.samples[31]);
            var out: [16]Frame = undefined;
            q.pull(&out);
            try t.expectEqual(32, q.report.first_blend_frames);
        } else {
            try t.expectEqual(audio.fade_frames, b.blend_frames);
            const previous = q.block(1).samples[16];
            var out: [16]Frame = undefined;
            q.pull(&out);
            try t.expectEqual(previous[0] * (255.0 / 256.0), out[0][0]);
            try t.expectEqual(previous[1] * (255.0 / 256.0), out[0][1]);
            try t.expectEqual(Frame{ 0, 0 }, out[15]);
        }
    }
    try t.expectEqual(0, q.report.missing_frames);
}

test "underruns zero fill, advance through lost time and discard late blocks" {
    var q: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io) };
    try publish(&q, 0, 1, 0, 0);
    var out: [audio.window + 11]Frame = undefined;
    q.pull(&out);
    for (out[audio.window..]) |pair| try t.expectEqual(Frame{ 0, 0 }, pair);
    q.pull(out[0..300]);
    for (out[0..300]) |pair| try t.expectEqual(Frame{ 0, 0 }, pair);
    try publish(&q, audio.window, 1, 0, 0);
    try consume(&q, out[0..300], audio.window + 311, 1);
    try t.expectEqual(@as(u64, 2), q.report.underruns);
    try t.expectEqual(@as(u64, 311), q.report.missing_frames);
    try t.expectEqual(@as(u64, 311), q.report.max_gap_frames);
}

test "fixed playback counts content only and pads just its own port" {
    const first = -613;
    const count = audio.window + 1;
    var q: audio.Queue = .{
        .io = t.io,
        .started_ns = audio.now(t.io),
        .position = .init(first),
        .end_frame = first + count,
        .meter = true,
    };
    const zero = Frame{ 0, 0 };
    var out: [audio.window + 11]Frame = undefined;
    // A callback without queued content does not certify playback.
    q.pull(out[0..7]);
    try t.expect(q.report.first_callback_ns == null);
    try t.expectEqual(first, q.position.load(.acquire));
    try publish(&q, first, 1, 0, 0);
    q.pull(&out);
    for (out[0..audio.window], 0..) |pair, i| try t.expectEqual(sample(first + @as(i64, @intCast(i)), 1), pair);
    for (out[audio.window..]) |pair| try t.expectEqual(zero, pair);
    try t.expect(q.report.first_callback_ns != null);
    try t.expect(q.report.completed_ns == null);
    try t.expectEqual(first + audio.window, q.position.load(.acquire));
    try publish(&q, first + audio.window, 1, 0, 0);
    const hash = q.report.checksum;
    q.pull(out[0..557]);
    const final = sample(first + audio.window, 1);
    try t.expectEqual(final, out[0]);
    for (out[1..557]) |pair| try t.expectEqual(zero, pair);
    var checksum = hash;
    for (final) |v| checksum = checksum *% 16777619 +% @as(u32, @bitCast(v));
    try t.expectEqual(checksum, q.report.checksum);
    try t.expectEqual(first + count, q.position.load(.acquire));
    try t.expectEqual(count + 18, q.report.output_frames);
    try t.expectEqual(18, q.report.missing_frames);
    try t.expectEqual(2, q.report.underruns);
    try t.expect(q.report.completed_ns.? >= q.report.first_callback_ns.?);
    const last = q.report;
    q.pull(&out);
    for (out) |pair| try t.expectEqual(zero, pair);
    try t.expectEqualDeep(last, q.report);
}

fn addChecksum(previous: u64, pair: Frame) u64 {
    var checksum = previous;
    for (pair) |v| checksum = checksum *% 16777619 +% @as(u32, @bitCast(v));
    return checksum;
}

test "mixing preserves earlier ports, meters each source privately and retires at independent ends" {
    const started = audio.now(t.io);
    const long_end = audio.window + 13;
    var short: audio.Queue = .{ .io = t.io, .started_ns = started, .meter = true, .position = .init(-7), .end_frame = 4 };
    var long: audio.Queue = .{ .io = t.io, .started_ns = started, .meter = true, .end_frame = long_end };
    var muted: audio.Queue = .{ .io = t.io, .started_ns = started, .meter = true, .silent = true, .end_frame = 5 };
    var quiet: audio.Queue = .{ .io = t.io, .started_ns = started, .meter = true, .end_frame = 8 };
    try publish(&short, -7, 1, 0, 0);
    try publish(&long, 0, 2, 0, 0);
    try publish(&long, audio.window, 2, 0, 0);
    try publish(&muted, 0, 3, 0, 0);
    try publish(&quiet, 0, 0, 0, 0);
    @memset(quiet.block(0).samples[0..8], .{ 0, 0 });
    const bus = Frame{ 0.125, -0.25 };
    var out: [long_end + 511]Frame = @splat(bus);
    for ([_][]Frame{ out[0..557], out[557..] }) |part| {
        short.mixInto(part);
        muted.mixInto(part);
        long.mixInto(part);
        quiet.mixInto(part);
    }
    var hashes = [_]u64{ 0, 0, 0 };
    for (out, 0..) |pair, i| {
        const at: i64 = @intCast(i);
        var expected = bus;
        if (i < 11) {
            const a = sample(at - 7, 1);
            hashes[0] = addChecksum(hashes[0], a);
            for (&expected, a) |*value, v| value.* += v;
        }
        if (i < long_end) {
            const b = sample(at, 2);
            hashes[1] = addChecksum(hashes[1], b);
            for (&expected, b) |*value, v| value.* += v;
        }
        if (i < 5) hashes[2] = addChecksum(hashes[2], sample(at, 3));
        try t.expectEqual(expected, pair);
    }
    for ([_]*audio.Queue{ &short, &long, &muted, &quiet }, [_]u64{ 11, long_end, 5, 8 }, [_]u64{ 1, 2, 1, 1 }, [_]u64{ hashes[0], hashes[1], hashes[2], 0 }) |q, frames, calls, checksum| {
        try t.expectEqual(frames, q.report.output_frames);
        try t.expectEqual(calls, q.report.callbacks);
        try t.expectEqual(checksum, q.report.checksum);
        try t.expectEqual(q.end_frame.?, q.report.content_frame);
        try t.expectEqual(0, q.report.missing_frames);
        try t.expect(q.report.first_callback_ns != null and q.report.completed_ns != null);
        try t.expectEqual(q != &quiet, q.report.first_signal_ns != null);
    }
    try t.expectEqual(@as(f32, 0), quiet.report.peak);
    try t.expectEqual(sample(4, 3)[0], muted.report.peak);
}

// Two real calls have different timestamps. Compare the presence of each
// event, and keep every non-timing counter in the equality check.
fn withoutTiming(stats: audio.Stats) audio.Stats {
    var result = stats;
    result.max_callback_ns = 0;
    inline for (.{ "first_callback_ns", "first_signal_ns", "completed_ns" }) |field| {
        if (@field(result, field) != null) @field(result, field) = 0;
    }
    return result;
}

test "one oversized mixed callback counts one gap and agrees with single-port pulls" {
    const frames = 65537;
    const ready = 2 * audio.window;
    const bus = Frame{ 0.25, 0.5 };
    const zero = Frame{ 0, 0 };
    const out = try t.allocator.alloc(Frame, frames);
    defer t.allocator.free(out);
    const solo = try t.allocator.alloc(Frame, frames);
    defer t.allocator.free(solo);
    for ([_]bool{ false, true }) |fixed| {
        var mixed: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io), .meter = true, .end_frame = if (fixed) ready + 13 else null };
        var reference = mixed;
        for ([_]*audio.Queue{ &mixed, &reference }) |q| {
            try publish(q, 0, 1, 0, 0);
            try publish(q, audio.window, 1, 0, 0);
        }
        @memset(out, bus);
        @memset(solo, bus);
        mixed.mixInto(out);
        reference.pull(solo);
        var checksum: u64 = 0;
        for (out, solo, 0..) |pair, single, i| {
            const expected = if (i < ready) sample(@intCast(i), 1) else zero;
            checksum = addChecksum(checksum, expected);
            try t.expectEqual(expected, single);
            try t.expectEqual(Frame{ bus[0] + expected[0], bus[1] + expected[1] }, pair);
        }
        try t.expectEqualDeep(withoutTiming(reference.report), withoutTiming(mixed.report));
        try t.expectEqual(checksum, mixed.report.checksum);
        try t.expectEqual(1, mixed.report.callbacks);
        try t.expectEqual(1, mixed.report.underruns);
        try t.expectEqual(frames - ready, mixed.report.missing_frames);
        try t.expectEqual(frames - ready, mixed.report.max_gap_frames);
        const next: i64 = if (fixed) ready else frames;
        try t.expectEqual(next, mixed.position.load(.acquire));
        try t.expect(mixed.report.completed_ns == null);
        for ([_]*audio.Queue{ &mixed, &reference }) |q| try publish(q, next, 1, 0, 0);
        @memset(out[0..29], bus);
        mixed.mixInto(out[0..29]);
        reference.pull(solo[0..29]);
        for (out[0..29], solo[0..29], 0..) |pair, single, i| {
            const expected = if (fixed and i >= 13) zero else sample(next + @as(i64, @intCast(i)), 1);
            if (!fixed or i < 13) checksum = addChecksum(checksum, expected);
            try t.expectEqual(expected, single);
            try t.expectEqual(Frame{ bus[0] + expected[0], bus[1] + expected[1] }, pair);
        }
        try t.expectEqualDeep(withoutTiming(reference.report), withoutTiming(mixed.report));
        try t.expectEqual(checksum, mixed.report.checksum);
        try t.expectEqual(fixed, mixed.report.completed_ns != null);
        try t.expectEqual(2, mixed.report.callbacks);
        try t.expectEqual(1, mixed.report.underruns);
        try t.expectEqual(frames - ready, mixed.report.missing_frames);
    }
}

test "an edit near the fixed endpoint shortens the fade and never reads the unused tail" {
    var q: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io), .end_frame = 12 };
    try publish(&q, 0, 1, 0, 0);
    const replacement = q.block(1);
    replacement.* = .{ .first = 0, .valid_from = 1, .seek = 0, .blend_frames = 0, .samples = undefined };
    @memset(replacement.samples[0..12], .{ 0, 0 });
    try t.expect(q.publishEdit(1, 0));
    var out: [256]Frame = undefined;
    q.pull(&out);
    try t.expectEqual(12, q.report.first_blend_frames);
    try t.expectEqual(12, q.report.output_frames);
    try t.expectEqual(0, q.report.missing_frames);
    try t.expect(out[10][0] != 0);
    for (out[11..]) |pair| try t.expectEqual(Frame{ 0, 0 }, pair);
}

test "bounded even when edits fill a stopped output, checksum before muting" {
    var q: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io), .meter = true, .silent = true };
    for (0..q.blocks.len) |i| try publish(&q, 0, @intCast(i), i, 0);
    try t.expectError(error.Full, publish(&q, 0, 9, 8, 0));
    var out: [100]Frame = undefined;
    q.pull(&out);
    for (out) |pair| try t.expectEqual(Frame{ 0, 0 }, pair);
    var checksum: u64 = 0;
    for (0..out.len) |i| {
        for (sample(@intCast(i), q.blocks.len - 1)) |v| checksum = checksum *% 16777619 +% @as(u32, @bitCast(v));
    }
    try t.expectEqual(checksum, q.report.checksum);
    try t.expectEqual(sample(out.len - 1, q.blocks.len - 1)[0], q.report.peak);
    try t.expectEqual(@as(u64, q.blocks.len - 1), q.head.load(.acquire));
    try publish(&q, 100, 100, q.blocks.len, 0);
    q.pull(&out);
    try t.expectEqual(sample(199, 100)[0], q.report.peak);
}

test "unaligned PCM, mono duplication, channel validation and no second latency shift" {
    var bytes: [17]u8 align(8) = undefined;
    const pcm = bytes[1..];
    const values = [_]f32{ 0.2, -0.3, 1.2, -1.4 };
    for (values, 0..) |v, i| std.mem.writeInt(u32, pcm[i * 4 ..][0..4], @bitCast(v), .little);
    var raw: host.media.Raw = .{ .audio = .{ .channels = 2, .frames = 2, .rate = 48000, .latency = 197, .pcm = pcm } };
    var out: [2]Frame = undefined;
    try audio.decode(raw, &out);
    try t.expectEqual(Frame{ 0.2, -0.3 }, out[0]);
    try t.expectEqual(Frame{ 1.2, -1.4 }, out[1]);
    raw.audio.?.channels = 1;
    try t.expectError(error.InvalidPCMLength, audio.decode(raw, &out));
    raw.audio.?.pcm = pcm[0..8];
    try audio.decode(raw, &out);
    try t.expectEqual(Frame{ 0.2, 0.2 }, out[0]);
    try t.expectEqual(Frame{ -0.3, -0.3 }, out[1]);
    raw.audio.?.channels = 4;
    try t.expectError(error.UnsupportedChannelLayout, audio.decode(raw, &out));
    raw.audio.?.rate = 44100;
    try t.expectError(error.InvalidAudioWindow, audio.decode(raw, &out));
    try t.expectError(error.NoAudio, audio.decode(.{}, &out));
    try t.expectError(error.InvalidTime, audio.frameAt(std.math.nan(f64)));
    try t.expectError(error.InvalidTime, audio.frameAt(1e15));
    try t.expectEqual(@as(i64, -12000), try audio.frameAt(-0.25));
}

test "nonintegral 44.1 kHz hardware callback sizes cross ring boundaries exactly" {
    var q: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io) };
    var out: [558]Frame = undefined;
    var read: usize = 0;
    var written: usize = 0;
    for (1..441) |callback| {
        const stop = callback * 512 * audio.rate / 44100;
        while (written < stop) {
            try publish(&q, @intCast(written), 1, 0, 0);
            written += audio.window;
        }
        try consume(&q, out[0 .. stop - read], @intCast(read), 1);
        read = stop;
    }
    try t.expectEqual(@as(u64, 0), q.report.missing_frames);
    try t.expectEqual(read, q.report.output_frames);
}

// Match the two channels of edit_monitor.py. The source starts 613 frames
// into the clip. Device frame numbers, including the cut, are zero based.
fn monitorSample(i: usize, right: bool) Frame {
    const j: i64 = @intCast(i + 613);
    const left: f32 = @floatFromInt(@mod(j * 137, 4093) - 2046);
    const other: f32 = @floatFromInt(1535 - @mod(j * 37, 3071));
    return .{ left / 32768, if (right) other / 32768 else 0 };
}

fn monitorBlock(q: *audio.Queue, index: usize, frame: usize, valid_from: usize) void {
    const b = q.block(index);
    b.first = @intCast(frame + 613);
    b.valid_from = valid_from;
    b.seek = 0;
    b.blend_frames = 0;
    for (&b.samples, 0..) |*pair, i| pair.* = monitorSample(frame + i, valid_from == 0);
}

fn callbackEnd(n: usize) usize {
    return (n * 512 * audio.rate + 44099) / 44100;
}

fn expectMonitor(out: []const Frame, cut: usize) !void {
    for (out, 0..) |pair, i| {
        var want = monitorSample(i, i < cut + 255);
        if (i >= cut and i < cut + 255) {
            want[1] *= @as(f32, @floatFromInt(cut + 255 - i)) / 256;
        }
        try t.expectEqual(want, pair);
    }
}

test "monitor switch keeps old PCM during a delayed second block at 44.1 kHz" {
    var q: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io), .meter = true, .position = .init(613) };
    var out: [callbackEnd(56)]Frame = undefined;
    var index: usize = 0;
    for (0..56) |n| {
        // Same render completions on every run. Device callbacks continue
        // through a three-callback render and then a six-callback render.
        const completed: usize = switch (n) {
            0 => 3,
            6 => 5,
            17 => 7,
            28 => 8,
            33 => 9,
            39 => 11,
            42 => 12,
            44 => 13,
            48 => 14,
            53 => 15,
            55 => 16,
            else => index,
        };
        while (index < completed) : (index += 1) {
            try t.expect(index - q.head.load(.acquire) < q.blocks.len);
            if (index < 8) {
                monitorBlock(&q, index, index * audio.window, 0);
                q.tail.publish();
            } else {
                monitorBlock(&q, index, callbackEnd(30) + (index - 8) * audio.window, 8);
                if (q.tail.load(.acquire) == 8) {
                    try t.expectEqual(index == 10, q.publishEdit(index, 0));
                } else q.tail.publish();
            }
        }
        q.pull(out[callbackEnd(n)..callbackEnd(n + 1)]);
    }
    const r = q.report;
    std.debug.print("monitor callbacks={d} frames={d} blocks={d} underruns={d} missing={d} gap={d} cut={?d} fade={d} checksum={d}\n", .{
        r.callbacks, r.output_frames, index, r.underruns, r.missing_frames, r.max_gap_frames, r.first_update_frame, r.first_blend_frames, r.checksum,
    });
    try t.expectEqual(0, r.underruns);
    try t.expectEqual(0, r.missing_frames);
    try t.expectEqual(0, r.max_gap_frames);
    try t.expectEqual(31208, r.output_frames);
    try t.expectEqual(21734, r.first_update_frame.?);
    try t.expectEqual(256, r.first_blend_frames);
    try t.expectEqual(4062037510442600992, r.checksum);
    try expectMonitor(&out, callbackEnd(39));
}

test "fast monitor edits do not wait for old PCM to drain, and late fades can cross both slot boundaries" {
    for ([_]usize{ 0, audio.window - 32, audio.window + 32 }) |delay| {
        var q: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io), .position = .init(613) };
        var out: [2 * audio.window]Frame = undefined;
        for (0..3) |i| {
            monitorBlock(&q, i, i * audio.window, 0);
            q.tail.publish();
        }
        monitorBlock(&q, 3, 0, 3);
        if (delay != 0) q.pull(out[0..delay]);
        try t.expect(!q.publishEdit(3, 0));
        try t.expectEqual(3, q.tail.load(.acquire));
        if (delay >= audio.window) {
            // A cold first window expired. Reuse its unpublished slot.
            monitorBlock(&q, 3, delay, 3);
            try t.expect(!q.publishEdit(3, 0));
        }
        monitorBlock(&q, 4, if (delay >= audio.window) delay + audio.window else audio.window, 3);
        if (delay == audio.window - 32) {
            try t.expect(!q.publishEdit(4, 0));
            monitorBlock(&q, 5, audio.window * 2, 3);
            try t.expect(q.publishEdit(5, 0));
        } else try t.expect(q.publishEdit(4, 0));
        q.pull(out[delay..]);
        try t.expectEqual(delay, q.report.first_update_frame.?);
        try t.expectEqual(256, q.report.first_blend_frames);
        try t.expectEqual(0, q.report.underruns);
        try expectMonitor(&out, delay);
    }
}

test "worker publishes consecutive edits through a full ring without reviving superseded PCM" {
    const j = host.j;
    const media = try env("CUTRANS_TEST_PLAYBACK_MEDIA");
    const tone = try env("CUTRANS_TEST_PLAYBACK_TONE");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var session = try host.Session.init(t.io, a, try env("CUTRANS_HOME"), try env("CUTRANS_RUNTIME"));
    defer session.deinit();
    var detail: ?j.S = null;
    for ([_]j.S{ media, tone }) |path| {
        _ = try session.call(a, "install", try j.obj(a, .{ .path = j.string(path) }), &detail);
    }
    const space = try j.str(try session.call(a, "blank", j.empty, &detail), "space");
    const comp = try session.call(a, "create", try j.obj(a, .{ .space = j.string(space), .plugin = j.string("test.tone") }), &detail);
    const id = try j.id(try j.field(comp, "id"));
    var rev = (try j.field(comp, "revision")).integer;
    var sink: Sink = .{};
    sink.resume_open.set(t.io);
    var p: audio.Playback = .{ .output = .{ .context = &sink, .open = Sink.open, .close = Sink.close } };
    defer p.deinit();
    try p.start(&session, a, space, id, rev, 0, null);
    try waitBlocks(&p, 3);

    var out: [512]Frame = undefined;
    p.queue.?.pull(&out);
    var middle: [512]Frame = undefined;
    for ([_]f64{ 0.02, 0.03, 0.04 }, 0..) |gain, i| {
        var patches = std.json.Array.init(a);
        try patches.append(try j.obj(a, .{ .op = j.string("replace"), .path = j.string("/gain"), .value = j.V{ .float = gain } }));
        const args = try j.obj(a, .{ .space = j.string(space), .id = j.int(id), .revision = j.int(rev), .patches = j.V{ .array = patches } });
        rev = (try j.field(try session.call(a, "patch", args, &detail), "revision")).integer;
        try p.update(&session);
        // The second edit can publish both replacement slots together
        // but there is no room for the third edit until the next pull.
        if (i == 0) try waitBlocks(&p, 6);
        if (i == 1) {
            try waitBlocks(&p, 8);
            const raw = try audio.readAudio(&session, a, space, id, rev, 512, middle.len, null);
            try audio.decode(.{ .audio = raw }, &middle);
        }
    }
    try t.expectEqual(8, p.stats().blocks);
    p.queue.?.pull(&out);
    try t.expectEqualSlices(Frame, middle[255..], out[255..]);
    try waitBlocks(&p, 11);
    const raw = try audio.readAudio(&session, a, space, id, rev, 1024, middle.len, null);
    try audio.decode(.{ .audio = raw }, &middle);
    p.queue.?.pull(&out);
    try t.expectEqualSlices(Frame, middle[255..], out[255..]);
    try t.expectEqual(3, p.stats().switches);
    try t.expectEqual(0, p.stats().underruns);
    try t.expectEqual(512, p.stats().first_update_frame.?);
}

test "inactive controls and repeated stop report no device activity" {
    var p: audio.Playback = .{ .output = null };
    defer p.deinit();
    try t.expectError(error.PlaybackStopped, p.seek(0));
    try t.expectError(error.InvalidTime, p.seek(std.math.inf(f64)));
    p.stop();
    p.stop();
    try t.expectEqual(@as(f64, 0), p.position());
    try t.expectEqual(@as(u64, 0), p.stats().callbacks);
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const report = try p.status(arena.allocator());
    try t.expect(!report.object.get("playing").?.bool);
    try t.expectEqual(@as(i64, 0), report.object.get("outputFrames").?.integer);
}

test "a stopped queue produces silence and its callback metering is frozen" {
    var q: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io), .meter = true };
    var out: [150]Frame = undefined;
    try publish(&q, 0, 1, 0, 0);
    try consume(&q, &out, 0, 1);
    const last = q.report;
    q.halted.store(true, .release);
    q.pull(&out);
    for (out) |pair| try t.expectEqual(Frame{ 0, 0 }, pair);
    try t.expectEqualDeep(last, q.report);
}

fn env(name: [:0]const u8) ![]const u8 {
    return std.mem.span(std.c.getenv(name) orelse return error.SkipZigTest);
}

// A manually clocked device with a controllable opening interval. Gate the
// device driver, never a plugin or the session, to force interleavings.
const Sink = struct {
    entered: std.Io.Event = .unset,
    resume_open: std.Io.Event = .unset,
    opens: usize = 0,
    starts: usize = 0,
    closes: usize = 0,
    fail: bool = false,
    fail_start: bool = false,
    queue: ?*audio.Queue = null,
    // These events belong to the virtual driver. Its operations should
    // never appear in the runtime's hardware output counters.
    open_ns: ?u64 = null,
    opened_ns: ?u64 = null,
    start_ns: ?u64 = null,
    started_ns: ?u64 = null,

    fn open(raw: ?*anyopaque, q: *audio.Queue) !*anyopaque {
        if (q.tail.load(.acquire) == 0) return error.EmptyAtOpen;
        return prepare(raw, q);
    }

    fn prepare(raw: ?*anyopaque, q: *audio.Queue) !*anyopaque {
        const s: *Sink = @ptrCast(@alignCast(raw.?));
        s.queue = q;
        s.open_ns = audio.now(q.io) - q.started_ns;
        s.entered.set(q.io);
        try s.resume_open.waitTimeout(q.io, .{ .duration = .{ .clock = .awake, .raw = .fromMilliseconds(5000) } });
        if (s.fail) return error.RejectedByDriver;
        s.opens += 1;
        s.opened_ns = audio.now(q.io) - q.started_ns;
        return s;
    }

    fn start(raw: *anyopaque) !void {
        const s: *Sink = @ptrCast(@alignCast(raw));
        const q = s.queue.?;
        if (q.tail.load(.acquire) == 0) return error.EmptyAtStart;
        s.starts += 1;
        s.start_ns = audio.now(q.io) - q.started_ns;
        if (s.fail_start) return error.StartFailed;
        // The OS can request samples before start returns.
        var frames: [64]Frame = undefined;
        q.pull(&frames);
        s.started_ns = audio.now(q.io) - q.started_ns;
    }

    fn close(raw: *anyopaque) void {
        const s: *Sink = @ptrCast(@alignCast(raw));
        s.closes += 1;
    }

    fn resumeLater(s: *Sink) void {
        std.Io.sleep(t.io, .fromMilliseconds(10), .awake) catch {};
        s.resume_open.set(t.io);
    }

    fn wait(s: *Sink) !void {
        try s.entered.waitTimeout(t.io, .{ .duration = .{ .clock = .awake, .raw = .fromMilliseconds(5000) } });
    }
};

const Interrupt = struct {
    fn stop(p: *audio.Playback, gate: *std.Io.Mutex) void {
        gate.lockUncancelable(t.io);
        defer gate.unlock(t.io);
        p.stop();
    }
};

test "one attached caller may stop a warming producer while another is waiting" {
    const j = host.j;
    const media = try env("CUTRANS_TEST_PLAYBACK_MEDIA");
    const tone = try env("CUTRANS_TEST_PLAYBACK_TONE");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var gate: std.Io.Mutex = .init;
    var sink: Sink = .{};
    var session = try host.Session.init(t.io, a, try env("CUTRANS_HOME"), try env("CUTRANS_RUNTIME"));
    defer session.deinit();
    var detail: ?j.S = null;
    for ([_]j.S{ media, tone }) |path| {
        _ = try session.call(a, "install", try j.obj(a, .{ .path = j.string(path) }), &detail);
    }
    const space = try j.str(try session.call(a, "blank", j.empty, &detail), "space");
    const comp = try session.call(a, "create", try j.obj(a, .{ .space = j.string(space), .plugin = j.string("test.tone") }), &detail);
    const id = try j.id(try j.field(comp, "id"));
    const rev = (try j.field(comp, "revision")).integer;
    session.gate = &gate;
    var p: audio.Playback = .{ .output = .{ .context = &sink, .open = Sink.prepare, .start = Sink.start, .close = Sink.close }, .async_start = true };
    defer p.deinit();
    defer sink.resume_open.set(t.io);

    try p.start(&session, a, space, id, rev, 0, null);
    try sink.wait();
    const end = audio.now(t.io) + 5 * std.time.ns_per_s;
    while (p.stats().first_block_ns == null) {
        try p.check();
        if (audio.now(t.io) >= end) return error.NoFirstBlock;
        try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
    }
    const preparing = try p.status(a);
    try t.expectEqualStrings("preparing", try j.str(preparing, "phase"));
    try t.expectEqualStrings("device", try j.str(preparing, "waitingFor"));
    try t.expect((try j.field(preparing, "playing")).bool);
    try t.expect((try j.field(preparing, "preparing")).bool);
    try t.expect((try j.field(preparing, "firstBlockNs")).integer >= (try j.field(preparing, "firstRenderNs")).integer);
    try t.expect(sink.open_ns.? >= (try j.field(preparing, "producerNs")).integer);
    try t.expect(sink.opened_ns == null and sink.start_ns == null);
    for ([_]j.S{ "deviceGeneration", "deviceAttachedNs", "firstCallbackNs", "stoppedNs" }) |key| {
        try t.expect(try j.field(preparing, key) == .null);
    }
    {
        // stop can take the gate only when the other caller releases it
        // in waitReady. Neither can depend on the driver returning.
        gate.lockUncancelable(t.io);
        const stopper = std.Thread.spawn(.{}, Interrupt.stop, .{ &p, &gate }) catch |err| {
            gate.unlock(t.io);
            return err;
        };
        defer stopper.join();
        defer gate.unlock(t.io);
        p.waitReady(t.io, &gate);
        try t.expect(p.queue == null);
        try t.expectEqual(@as(u64, 0), p.stats().callbacks);
        try t.expect(p.stats().stopped_ns.? >= p.stats().first_block_ns.?);
    }
    _ = try session.background(a, "close", try j.obj(a, .{ .space = j.string(space) }), &detail, null, null);
    sink.resume_open.set(t.io);
    session.playback_hub.producers.drain();
    try t.expectEqual(@as(usize, 1), sink.opens);
    try t.expectEqual(@as(usize, 0), sink.starts);
    try t.expectEqual(sink.opens, sink.closes);
}

fn waitBlocks(p: *audio.Playback, count: u64) !void {
    const end = audio.now(t.io) + 5 * std.time.ns_per_s;
    while (p.stats().blocks < count) {
        try p.check();
        if (audio.now(t.io) >= end) return error.NoPrefetch;
        try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
    }
}

test "real worker prewarms, coalesces seeks, pins revisions and closes a racing device once" {
    const j = host.j;
    const media = try env("CUTRANS_TEST_PLAYBACK_MEDIA");
    const tone = try env("CUTRANS_TEST_PLAYBACK_TONE");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var session = try host.Session.init(t.io, a, try env("CUTRANS_HOME"), try env("CUTRANS_RUNTIME"));
    defer session.deinit();
    var detail: ?j.S = null;
    for ([_]j.S{ media, tone }) |path| {
        _ = try session.call(a, "install", try j.obj(a, .{ .path = j.string(path) }), &detail);
    }
    const space = try j.str(try session.call(a, "blank", j.empty, &detail), "space");
    const comp = try session.call(a, "create", try j.obj(a, .{ .space = j.string(space), .plugin = j.string("test.tone") }), &detail);
    const id = try j.id(try j.field(comp, "id"));
    var rev = (try j.field(comp, "revision")).integer;
    var sink: Sink = .{};
    var p: audio.Playback = .{ .output = .{ .context = &sink, .open = Sink.open, .close = Sink.close }, .async_start = true };
    defer p.deinit();
    defer sink.resume_open.set(t.io);

    try p.start(&session, a, space, id, rev, 0.125, null);
    try sink.wait();
    try t.expect((try j.field(try p.status(a), "preparing")).bool);
    try p.seek(3);
    try p.seek(-0.125);
    // More edits than the history limit, all outside the render read set.
    for (0..100) |i| {
        const rename = try j.obj(a, .{ .space = j.string(space), .id = j.int(id), .title = j.string(try a.print("title {d}", .{i})) });
        rev = (try j.field(try session.call(a, "rename", rename, &detail), "revision")).integer;
        try p.update(&session);
    }
    sink.resume_open.set(t.io);
    try waitBlocks(&p, 4);
    try t.expectEqual(@as(u64, 1), p.stats().switches);
    try t.expectEqual(rev, (try j.field(try p.status(a), "revision")).integer);
    // A driver may already be attached and have a queue of PCM but never
    // have called pull. A meter-disabled or silent stream advances too.
    try t.expectEqualStrings("preparing", try j.str(try p.status(a), "phase"));
    try t.expectEqualStrings("firstCallback", try j.str(try p.status(a), "waitingFor"));
    try t.expectEqual(@as(f64, 0.125), (try j.field(try p.status(a), "t")).float);
    try t.expectEqual(@as(i64, 6000), p.stats().content_frame);
    var expected: [512]Frame = undefined;
    var actual: [512]Frame = undefined;
    const raw = try audio.readAudio(&session, a, space, id, rev, -6000, expected.len, null);
    try audio.decode(.{ .audio = raw }, &expected);
    p.queue.?.pull(&actual);
    try t.expectEqualStrings("playing", try j.str(try p.status(a), "phase"));
    try t.expectEqualSlices(Frame, &expected, &actual);
    // Switch to the polarity-inverting player and back with no device
    // restart. The content immediately after the last sample must follow.
    for ([_]?j.S{ "test.tone", null }, 0..) |player, i| {
        const next = p.stats().blocks + 3;
        try p.pumpPlayer(&session, space, id, rev, -0.125, player);
        try waitBlocks(&p, next);
        const frame = -6000 + @as(i64, @intCast((i + 1) * actual.len));
        const source = try audio.readAudio(&session, a, space, id, rev, frame, actual.len, null);
        var reference: [512]Frame = undefined;
        try audio.decode(.{ .audio = source }, &reference);
        p.queue.?.pull(&actual);
        for (reference, actual) |want, got| {
            const left = if (player == null) want[0] else -want[0];
            try t.expectEqual(Frame{ left, left }, got);
        }
    }
    try t.expectEqual(@as(u64, 3), p.stats().switches);
    p.stop();
    try t.expectEqualStrings("stopped", try j.str(try p.status(a), "phase"));
    try t.expectEqual(@as(usize, 1), sink.opens);
    try t.expectEqual(sink.opens, sink.closes);

    sink.entered.reset();
    sink.resume_open.reset();
    try p.start(&session, a, space, id, rev, 0, null);
    try sink.wait();
    const resume_thread = try std.Thread.spawn(.{}, Sink.resumeLater, .{&sink});
    p.stop();
    resume_thread.join();
    try t.expectEqual(@as(usize, 2), sink.opens);
    try t.expectEqual(sink.opens, sink.closes);

    sink.fail = true;
    p.async_start = false;
    try t.expectError(error.RejectedByDriver, p.start(&session, a, space, id, rev, 0, null));
    try t.expect(p.queue == null);
    sink.fail = false;
    var split: Sink = .{ .fail_start = true };
    split.resume_open.set(t.io);
    p.output = .{ .context = &split, .open = Sink.prepare, .start = Sink.start, .close = Sink.close };
    try t.expectError(error.StartFailed, p.start(&session, a, space, id, rev, 0, null));
    try t.expectEqualStrings("failed", try j.str(try p.status(a), "phase"));
    try t.expectEqual(@as(usize, 1), split.closes);
    try t.expect(split.start_ns != null and split.started_ns == null);
    try t.expect(p.stats().first_callback_ns == null);
    split.fail_start = false;
    try p.start(&session, a, space, id, rev, 0, null);
    p.stop();
    const r = p.stats();
    try t.expect(r.first_block_ns.? <= split.start_ns.?);
    try t.expect(split.opened_ns.? <= split.start_ns.?);
    try t.expect(split.start_ns.? <= r.first_callback_ns.?);
    try t.expect(r.first_callback_ns.? <= split.started_ns.?);
    try t.expect(split.started_ns.? <= r.stopped_ns.?);
    try t.expectEqual(@as(u64, 64), r.output_frames);
    try t.expectEqual(@as(usize, 2), split.starts);
    try t.expectEqual(split.opens, split.closes);
    p.output = .{ .context = &sink, .open = Sink.open, .close = Sink.close };
    const graph = session.spaces.get(space).?.store.current();
    try p.pumpDraft(&session, space, id, graph, -0.125, null);
    _ = try session.call(a, "close", try j.obj(a, .{ .space = j.string(space) }), &detail);
    p.queue.?.pull(&actual);
    try t.expectEqualSlices(Frame, &expected, &actual);
    p.stop();
    try t.expectEqual(@as(usize, 3), sink.opens);
    try t.expectEqual(sink.opens, sink.closes);
}
