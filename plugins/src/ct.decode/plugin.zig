//! The four projections share one decoder kernel. State belongs to one render
//! instance and is disposable, including the forward reader and recent images.
const std = @import("std");
const ct = @import("cutrans");
const io = @import("backend.zig");
const Video = @import("video.zig");
const Wave = @import("wave.zig");
const sound = @import("audio.zig").sound;

extern fn malloc(usize) ?*anyopaque;
extern fn free(*anyopaque) void;

// Only the input bytes and track index are shared. Never share the video
// generator, forward reader, PCM cursor or a mutable image source.
const Input = struct {
    bytes: []const u8,
    wave: ?Wave,
    issue: *io.Issue,
    failed: bool = false,

    fn detect(bytes: []const u8) io.Type {
        if (bytes.len < 12) return .mov;
        if (std.mem.eql(u8, bytes[0..4], "RIFF") and std.mem.eql(u8, bytes[8..12], "WAVE")) return .wav;
        if (std.mem.eql(u8, bytes[4..8], "ftyp") and !std.mem.eql(u8, bytes[8..12], "qt  ")) return .mp4;
        return .mov;
    }

    const Index = struct {
        raw: *io.Index,
        encoded: ct.Memory.Ticket,
        framework: ct.Memory.Ticket,

        fn create(input: *Input, memory: *ct.Memory) !*Index {
            const allocator = memory.allocator();
            const index = try allocator.create(Index);
            errdefer allocator.destroy(index);
            // NSData owns the immutable encoded copy, including any copy-on-write
            // mapping. Its payload length is exact. Framework internals are opaque.
            const encoded = memory.account(input.bytes.len, .known) orelse return error.OutOfMemory;
            errdefer encoded.release();
            const framework = memory.account(0, .unknown) orelse return error.OutOfMemory;
            errdefer framework.release();
            const raw = io.dec_index(
                input.bytes.ptr,
                input.bytes.len,
                if (input.wave != null) .raw else detect(input.bytes),
                memory,
                encoded.token,
                framework.token,
                &input.failed,
                input.issue,
            ) orelse return error.ProbeFailed;
            index.* = .{ .raw = raw, .encoded = encoded, .framework = framework };
            return index;
        }
    };

    fn build(arg: ?*anyopaque, memory: *ct.Memory) callconv(.c) ?*anyopaque {
        const input: *Input = @ptrCast(@alignCast(arg.?));
        return Index.create(input, memory) catch null;
    }

    fn drop(ptr: ?*anyopaque, memory: *ct.Memory) callconv(.c) void {
        const index: *Index = @ptrCast(@alignCast(ptr.?));
        io.dec_close(index.raw);
        index.framework.release();
        index.encoded.release();
        memory.allocator().destroy(index);
    }

    fn open(input: *Input, c: ct.Call, digest: []const u8, signal: ct.Signal, info: *io.Info) error{Cancelled}!?*io.Media {
        var status: ct.InstanceStatus = .unavailable;
        const lease = c.acquire(.{
            .status = &status,
            .kind = "media-index/1",
            .key = digest,
        }, input, build, drop);
        defer if (lease) |held| held.release();
        if (status == .cancelled or c.cancelled()) return error.Cancelled;
        if (input.failed or (lease == null and status != .budget)) return null;
        // A denied allocation can occur even after entering the constructor.
        // The same factory also works with call storage and no pool budget.
        const index: *Index = if (lease) |held| @ptrCast(@alignCast(held.object)) else Index.create(input, c.memory()) catch return null;
        defer if (lease == null) drop(index, c.memory());
        if (c.cancelled()) return error.Cancelled;
        return io.dec_open(index.raw, signal != .audio, signal != .image, info, input.issue);
    }
};

const Source = struct {
    digest: [64]u8,
    signal: ct.Signal,
    media: *io.Media,
    info: io.Info,
    wave: ?Wave,
    video: Video,

    fn release(handle: ?*anyopaque) callconv(.c) void {
        const source: *Source = @ptrCast(@alignCast(handle orelse return));
        source.video.close(source.media);
        io.dec_close(source.media);
        free(source);
    }

    fn open(c: ct.Call, id: u64, digest: []const u8, signal: ct.Signal, issue: *io.Issue) error{Cancelled}!?*Source {
        const state = c.state();
        const tag = "ct.decode.source";
        var needed = signal;
        if (c.get(state, "source")) |saved| {
            const source: *Source = @ptrCast(@alignCast(c.handle(saved, tag) orelse return null));
            if (std.mem.eql(u8, &source.digest, digest)) {
                if (source.signal == .both or source.signal == signal or source.info.still != null) return source;
                // Both components have now been requested. Avoid reopening
                // repeatedly if the caller alternates between them.
                needed = .both;
            }
        }
        const bytes = c.data(c.asset(id) orelse return null) orelse return null;
        if (bytes.len < 8) return null;
        var info: io.Info = undefined;
        var input = Input{ .bytes = bytes, .wave = Wave.parse(bytes), .issue = issue };
        const media = (try input.open(c, digest, needed, &info)) orelse return null;
        if (input.wave) |wave| {
            if (info.bytes == null) {
                io.dec_close(media);
                return null;
            }
            needed = .both; // No picture and no extra reader to open.
            info.channels = wave.channels;
            info.audio_end = @as(f64, @floatFromInt(wave.frames)) / @as(f64, @floatFromInt(wave.rate));
        }
        const source: *Source = @ptrCast(@alignCast(malloc(@sizeOf(Source)) orelse {
            io.dec_close(media);
            return null;
        }));
        source.* = .{
            .digest = digest[0..64].*,
            .signal = needed,
            .media = media,
            .info = info,
            .wave = input.wave,
            .video = Video.init(info.frame_bytes),
        };
        if (state) |fields| {
            // Shared storage keeps its original accounting even after trim.
            // Do not charge another copy or a guessed future frame count here.
            const cost = @sizeOf(Source) +| info.still_bytes;
            const handle = c.resource(tag, source, cost, release, null) orelse {
                release(source);
                return null;
            };
            c.put(fields, "source", handle);
        }
        return source;
    }
};

fn picture(c: ct.Call, source: ?*Source, offset: f64) ct.Value {
    const q = c.request();
    const tile = ct.Region.parse(c, q) orelse return c.fail("画面区域无效");
    const out = c.buffer(tile.byteCount()) orelse return c.fail("无法分配画面");
    const src = source orelse return out.value;
    const t = c.number(q, "t");
    if (t + offset < 0) return out.value;
    var issue: io.Issue = .{};
    const frame = src.info.still orelse blk: {
        const when = Video.locate(src.media, src.info, t, offset) orelse return out.value;
        break :blk src.video.frame(src.media, &src.info, when, c.raw.accessHint, &issue) orelse
            return c.fail(issue.reason("无法解码视频帧"));
    };
    const w: usize = @intFromFloat(c.number(q, "width"));
    const h: usize = @intFromFloat(c.number(q, "height"));
    if (!Video.draw(out.bytes, tile, w, h, frame, src.info.direct))
        return c.fail("无法绘制 sRGB 画面");
    return out.value;
}

fn render(raw: *ct.CT, values: ct.Value, mode: ct.Signal) ct.Value {
    const c = ct.Call{ .raw = raw };
    if (c.cancelled()) return null;
    const id: u64 = @intFromFloat(c.number(values, "asset"));
    const offset = c.number(values, "offset");
    const signal = if (mode == .both) ct.Signal.parse(c, c.request()) orelse
        return c.fail("影音取样内容无效") else mode;
    var issue: io.Issue = .{};
    var src: ?*Source = null;
    if (id != 0) {
        // Trace the input even on a private hit or before the picture starts.
        // Only audio needs the track's channel count for leading silence.
        const digest = std.mem.span(c.assetDigest(id) orelse return c.fail("无法取得素材摘要"));
        if (digest.len != 64) return c.fail("素材摘要无效");
        const needs_picture = signal != .audio and c.number(c.request(), "t") + offset >= 0;
        if (needs_picture or signal != .image) {
            src = (Source.open(c, id, digest, if (needs_picture) signal else .audio, &issue) catch return null) orelse
                return c.fail(issue.reason("无法解码此素材，请检查图片、WAV 或影片内容"));
        }
    }
    defer if (c.state() == null) Source.release(src);
    const image = if (signal != .audio) picture(c, src, offset) orelse return null else null;
    if (mode == .image) return image;
    const audio = if (signal != .image) sound(c, src, offset) orelse return null else null;
    if (mode == .audio) return audio;
    return ct.Signal.value(c, image, audio) orelse c.fail("无法创建影音对象");
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    return render(raw, values, .both);
}
export fn ct_decode_image(raw: *ct.CT, values: ct.Value) ct.Value {
    return render(raw, values, .image);
}
export fn ct_decode_video(raw: *ct.CT, values: ct.Value) ct.Value {
    return render(raw, values, .image);
}
export fn ct_decode_audio(raw: *ct.CT, values: ct.Value) ct.Value {
    return render(raw, values, .audio);
}
