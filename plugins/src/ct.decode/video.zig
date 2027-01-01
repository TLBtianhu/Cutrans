const std = @import("std");
const ct = @import("cutrans");
const io = @import("backend.zig");
const Video = @This();
const Time = io.Time;
const Image = io.Image;

// Closed end for a seek (we only know the image up to this request).
// Open end for a pair of consecutive presentation timestamps.
const Shown = struct {
    image: *Image,
    start: Time,
    end: Time,
    closed: bool,

    fn covers(item: Shown, t: Time) bool {
        if (t.order(item.start) == .lt) return false;
        return switch (t.order(item.end)) {
            .lt => true,
            .eq => item.closed,
            .gt => false,
        };
    }
};

const max_slots = 3;
recent: [max_slots]?Shown = @splat(null),
slots: usize = max_slots,
cursor: usize = 0,
last: ?Time = null,
ahead: ?*io.Sample = null,
stamp: Time = .{},
active: bool = false,

pub fn init(frame_bytes: usize) Video {
    // Allow A/B/C/B/A comparisons up to full HD. On larger rasters retaining
    // a third image would cost another 31.6 MiB at UHD resolution.
    return .{ .slots = if (frame_bytes > 9_000_000) 2 else max_slots };
}

fn finish(v: *Video, media: *io.Media) void {
    if (v.ahead) |sample| io.dec_drop(sample);
    if (v.active) io.dec_end(media);
    v.ahead = null;
    v.active = false;
}

pub fn close(v: *Video, media: *io.Media) void {
    v.finish(media);
    for (v.recent) |entry| if (entry) |item| io.dec_release(item.image);
}

// A track tick can be far shorter than a frame. Locate the edit before
// flooring to a tick, since the track can have a fractional leading edit.
pub fn locate(media: *io.Media, info: io.Info, request: f64, offset: f64) ?Time {
    const t = request + offset;
    if (info.video_scale <= 0 or !std.math.isFinite(t)) return null;
    const scale: f64 = @floatFromInt(info.video_scale);
    const epsilon = @min(0.001 / scale, 8 * std.math.floatEps(f64) * (@abs(request) + @abs(offset) + 1));
    for (0..info.segments) |i| {
        var edit: io.Segment = undefined;
        if (!io.dec_segment(media, i, &edit)) return null;
        const start = edit.start.seconds();
        if (t + epsilon < start or t + epsilon >= edit.until.seconds()) continue;
        if (edit.empty) return null;
        var ticks = (t - start) * scale;
        if (!(ticks < 0x1p63)) return null;
        if (@abs(ticks - @round(ticks)) <= epsilon * scale) ticks = @round(ticks);
        var time: Time = undefined;
        if (!io.dec_time(&edit.start, @intFromFloat(@max(0, ticks)), info.video_scale, &time)) return null;
        return time;
    }
    return null;
}

fn remember(v: *Video, image: *Image, start: Time, end: Time, closed: bool) *Image {
    if (v.recent[v.cursor]) |old| io.dec_release(old.image);
    v.recent[v.cursor] = .{ .image = image, .start = start, .end = end, .closed = closed };
    v.cursor = (v.cursor + 1) % v.slots;
    return image;
}

const max_step = 0.25;
const max_pulls = 12;

fn forward(v: *Video, media: *io.Media, info: *io.Info, t: Time, hint: u32) ?*Image {
    if (!info.direct) return null;
    const speculative = hint == ct.abi.CT_ACCESS_PREDICTED;
    const last = v.last;
    // A failed prediction should not train our next seek or open another reader.
    if (speculative and !v.active) return null;
    if (!speculative) v.last = t;
    if (last) |previous| {
        const step = t.seconds() - previous.seconds();
        if (step <= 0 or step > max_step) {
            if (!speculative) v.finish(media);
            return null;
        }
    } else if (hint != ct.abi.CT_ACCESS_SEQUENCE) return null;

    if (v.ahead != null) {
        const lead = t.seconds() - v.stamp.seconds();
        if (lead < 0 or lead > max_step) {
            if (speculative) return null;
            v.finish(media);
        }
    }
    if (!v.active) {
        // Only a declared sequence, or observed nearby forward motion, is
        // worth the startup cost. Never infer the next source timestamp.
        if (!io.dec_begin(media, &t)) {
            info.direct = false;
            return null;
        }
        v.active = true;
    }
    // A long run of consumed predictions may be the only calls we see.
    // Judge their step from the actual reader, never from a stale first frame.
    v.last = t;
    var failed = false;
    if (v.ahead == null) v.ahead = io.dec_pull(media, &v.stamp, &failed);
    var pulls: usize = 0;
    while (v.ahead) |sample| {
        const start = v.stamp;
        switch (t.order(start)) {
            .lt => break,
            .eq => {
                // At an exact boundary do not block for the following sample.
                if (io.dec_image(sample)) |image| return v.remember(image, start, start, true);
                break;
            },
            .gt => {},
        }
        if (pulls >= max_pulls) break;
        pulls += 1;
        defer io.dec_drop(sample);
        v.ahead = io.dec_pull(media, &v.stamp, &failed);
        if (failed) break;
        if (v.ahead == null or t.order(v.stamp) == .lt) {
            // At stream end only the requested instant is known.
            const image = io.dec_image(sample) orelse break;
            if (v.ahead == null) {
                v.finish(media);
                return v.remember(image, start, t, true);
            }
            return v.remember(image, start, v.stamp, false);
        }
    }
    v.finish(media);
    return null;
}

pub fn frame(v: *Video, media: *io.Media, info: *io.Info, t: Time, hint: u32, issue: *io.Issue) ?*Image {
    for (v.recent) |entry| {
        const item = entry orelse continue;
        if (item.covers(t)) return item.image;
    }
    if (v.forward(media, info, t, hint)) |image| return image;
    var actual: Time = .{};
    const result = io.dec_seek(media, &t, &actual, issue) orelse return null;
    if (actual.scale <= 0 or actual.order(t) == .gt) actual = t;
    return v.remember(result, actual, t, true);
}

// The platform drawing surface contains premultiplied sRGB. Deliver straight
// RGBA. The ABI is little-endian, so the high byte of each word is alpha.
fn straight(bytes: []u8) void {
    var p = bytes;
    while (p.len > 0) {
        const n = @min(p.len, 64);
        if (n == 64) {
            const words: *align(1) const [4]@Vector(4, u32) = @ptrCast(p.ptr);
            const mask = words[0] & words[1] & words[2] & words[3];
            if (@reduce(.Min, mask) >= 0xff000000) {
                p = p[n..];
                continue;
            }
        }
        var i: usize = 0;
        while (i < n) : (i += 4) {
            const a: u32 = p[i + 3];
            if (a > 0 and a < 255) {
                for (p[i..][0..3]) |*byte|
                    byte.* = @intCast(@min(255, (@as(u32, byte.*) * 255 + a / 2) / a));
            }
        }
        p = p[n..];
    }
}

// Limit parallelism across concurrent instances of this module. The second
// caller never waits. Pixels, samples and media handles are not shared.
var busy: bool = false;
const max_strips = 8;
const Job = struct {
    bytes: [*]u8,
    width: usize,
    height: usize,
    image: *Image,
    count: usize,
    ok: [max_strips]bool = @splat(false),

    fn strip(ctx: *anyopaque, i: usize) callconv(.c) void {
        const job: *Job = @ptrCast(@alignCast(ctx));
        const y = job.height * i / job.count;
        const rows = job.height * (i + 1) / job.count - y;
        job.ok[i] = io.dec_blit(job.image, job.bytes + 4 * job.width * y, job.width, rows, job.width, job.height, 0, y, true);
    }

    fn run(job: *Job) bool {
        if (@atomicRmw(bool, &busy, .Xchg, true, .monotonic)) return false;
        defer @atomicStore(bool, &busy, false, .monotonic);
        io.dec_parallel(job.count, job, strip);
        return std.mem.allEqual(bool, job.ok[0..job.count], true);
    }
};

pub fn draw(bytes: []u8, tile: ct.Region, w: usize, h: usize, image: *Image, direct: bool) bool {
    const width: usize = @intCast(tile.width);
    const height: usize = @intCast(tile.height);
    const mega = 1024 * 1024;
    if (direct and width == w and height == h and w * h >= 4 * mega and h >= max_strips and
        io.dec_opaque(image, w, h))
    {
        var job = Job{ .bytes = bytes.ptr, .image = image, .width = w, .height = h, .count = @min(max_strips, 1 + (w * h - 1) / mega) };
        if (job.run()) return true;
    }
    if (!io.dec_blit(image, bytes.ptr, width, height, w, h, @intCast(tile.x), @intCast(tile.y), false))
        return false;
    straight(bytes);
    return true;
}
