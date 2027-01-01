//! The graph and the desktop share the same immutable, request-owned media.
//! Only a terminal response crossing the JSON boundary needs PNG/WAV and base64.
const std = @import("std");
const j = @import("../values.zig");
const Pool = @import("../execution/bridge_pool.zig").Pool;
pub const storage = @import("pixel_block.zig");
pub const pages = @import("value_pages.zig");
pub const device = @import("device.zig");
pub const Block = storage.Block;
pub const Codecs = @import("codecs.zig").Codecs;
const A = j.A;
const V = j.V;
const S = j.S;
const eq = j.eq;

const manifest = @import("../validator/manifest.zig");
pub const supportsSignal = manifest.supportsSignal;

pub const Image = struct {
    width: u32,
    height: u32,
    rgba: S = &.{}, // tightly packed RGBA8, straight alpha, top row first
    texture: ?device.Texture = null,
    block: ?*Block = null,
    bgra: S = &.{},

    pub fn backend(img: Image) S {
        return if (img.texture) |tex| tex.backend.name else "cpu";
    }

    pub fn valid(img: Image) bool {
        const count = @as(u64, img.width) * img.height;
        if (count == 0 or count > std.math.maxInt(i32) / 4) return false;
        if (img.texture) |tex| return img.rgba.len == 0 and tex.bounds.width == img.width and tex.bounds.height == img.height;
        return img.rgba.len == count * 4;
    }

    /// Retain only the original. The graph's own page can outlive it.
    /// An unowned asset, small arena leaf or foreign buffer needs one copy.
    pub fn owned(img: Image) !Image {
        if (!img.valid()) return error.InvalidImageSize;
        var out = img;
        out.bgra = &.{};
        if (img.block) |block| {
            out.block = block.retain();
        } else if (img.texture) |tex| {
            out.block = try Block.fromTexture(tex);
        } else {
            const block = try Block.create(img.rgba.len);
            @memcpy(block.memory, img.rgba);
            block.mark(img.rgba.len);
            out.block = block;
            out.rgba = block.memory;
        }
        return out;
    }

    pub fn retain(img: Image) Image {
        const block = img.block.?.retain();
        if (img.bgra.len != 0) _ = block.view(null) catch unreachable;
        return img;
    }

    pub fn release(img: Image) void {
        const block = img.block orelse return;
        if (img.bgra.len != 0) block.unview();
        block.release();
    }

    pub const Read = struct {
        image: Image,
        plane: ?storage.Read = null,

        pub fn release(r: Read) void {
            if (r.plane) |p| p.release() else r.image.release();
        }
    };

    /// A read keeps the original block or a readback alive until release.
    /// Unowned CPU bytes stay borrowed for the duration of the evaluation.
    pub fn cpu(img: Image) !Read {
        return img.cpuRegion(.{ .width = img.width, .height = img.height });
    }

    /// The returned plane may cover more pixels than the requested area.
    /// Account for its origin when indexing it in original coordinates.
    pub fn cpuRegion(img: Image, rect: storage.Rect) !Read {
        const bounds = storage.Rect{ .width = img.width, .height = img.height };
        if (!bounds.contains(rect)) return error.InvalidImageRegion;
        if (img.rgba.len != 0) {
            var cpu_image = img;
            cpu_image.bgra = &.{};
            if (img.block) |block| cpu_image.block = block.retain();
            return .{ .image = cpu_image };
        }
        const block = img.block orelse return error.MissingImageOwner;
        const plane = try block.read(rect);
        return .{
            .plane = plane,
            .image = .{ .width = plane.rect.width, .height = plane.rect.height, .rgba = plane.bytes },
        };
    }

    pub fn prepare(img: *Image, convert: storage.Convert) !void {
        if (img.block == null) img.* = try img.owned();
        if (img.texture) |tex| if (tex.canDisplay()) return;
        if (img.bgra.len == 0) img.bgra = try img.block.?.view(convert);
    }

    pub fn display(img: Image) S {
        return img.bgra;
    }

    pub fn cost(img: Image) usize {
        const original = if (img.block) |block| block.cost else img.rgba.len;
        return original + std.mem.alignForward(usize, img.bgra.len, std.heap.pageSize());
    }
};

pub const Audio = struct {
    channels: u16,
    rate: u32,
    frames: u32,
    latency: i64,
    pcm: []const u8, // interleaved little-endian Float32, already time aligned
};

pub const Raw = struct {
    document: ?*pages.Document = null,
    image: ?Image = null,
    audio: ?Audio = null,
    bytes: ?S = null,
    // Owned only for explicit two-sided previews. The request's arena
    // holds the descriptor, both retained image planes are released here.
    original: ?*Raw = null,
    stamp: ?*@import("../editing/reads.zig").Stamp = null,

    pub fn deinit(raw: *Raw) void {
        if (raw.document) |doc| doc.release();
        if (raw.original) |original| original.deinit();
        if (raw.image) |img| img.release();
        raw.* = .{ .stamp = raw.stamp };
    }

    pub fn detach(raw: *Raw, a: A, pool: *const Pool) !void {
        if (raw.image) |*img| {
            if (pool.backing(img.rgba)) |block| {
                img.block = block.retain();
            } else img.* = try img.owned();
        }
        if (raw.audio) |*sound| sound.pcm = try a.dupe(u8, sound.pcm);
        if (raw.bytes) |bytes| raw.bytes = try a.dupe(u8, bytes);
    }
};

/// Layout fields declared by the format were already normalized for the
/// projection. Only the player or editor gets any additional output sizes.
pub fn outputRequest(a: A, base: V, raw: V, transport: S) !V {
    var own = try j.copy(a, base);
    for (manifest.layoutFields, [_]i64{ 640, 360, 48000, 2048 }) |key, fallback| {
        if (own.object.contains(key) or !manifest.needsLayoutField(transport, key)) continue;
        const n = if (j.get(raw, key)) |value| try manifest.requestSize(value) else fallback;
        try own.object.put(a, key, j.int(n));
    }
    try manifest.checkArea(own);
    return own;
}

fn size(request: V, name: S) !u32 {
    return @intCast(try manifest.requestSize(try j.field(request, name)));
}

/// The format owner opts in through its native raster and request schema.
/// A player drawing an opaque projection must not inherit these semantics.
pub const Extent = struct { width: u32, height: u32 };

fn span(area: V, key: S, dimension: S, frame: i64) !u32 {
    const offset = try j.number(try j.field(area, key));
    const length = try j.number(try j.field(area, dimension));
    if (offset < 0 or offset >= frame or length < 0 or length > frame - offset)
        return error.InvalidImageRegion;
    return @intCast(if (length == 0) frame - offset else length);
}

pub fn region(fmt: V, request: V) !?Extent {
    const area = j.get(request, "region") orelse return null;
    const as = j.str(fmt, "present") catch return null;
    if (!eq(as, "image") and !eq(as, "av")) return null;
    const params = j.get(fmt, "request") orelse return null;
    const args = j.get(params, "fields") orelse return null;
    const spec = j.get(args, "region") orelse return null;
    if (!eq(j.str(spec, "type") catch return null, "object")) return null;
    const fields = j.get(spec, "fields") orelse return null;
    for ([_]S{ "x", "y", "width", "height" }) |key| {
        const field = j.get(fields, key) orelse return null;
        if (!eq(j.str(field, "type") catch return null, "integer")) return null;
    }
    return .{
        .width = try span(area, "x", "width", try size(request, "width")),
        .height = try span(area, "y", "height", try size(request, "height")),
    };
}

fn readImage(pool: *const Pool, request: V, result: V, tile: ?Extent, player: bool) !Image {
    const width = try size(request, "width");
    const height = try size(request, "height");
    const pixels = @as(usize, width) * height;
    if (pixels > std.math.maxInt(i32) / 4) return error.InvalidRequestSize;
    if (player and pool.isResource(result)) return .{
        .width = width,
        .height = height,
        .texture = try device.fromResource(pool.lookup(result).?.resource, width, height),
    };
    const rgba = pool.data(result) orelse return error.ExpectedRGBA;
    if (pool.backing(rgba)) |block| block.mark(0);
    if (rgba.len != pixels * 4) {
        const r = tile orelse return error.InvalidRGBALength;
        if (rgba.len != @as(usize, r.width) * r.height * 4) return error.InvalidRGBALength;
        return .{ .width = r.width, .height = r.height, .rgba = rgba };
    }
    return .{ .width = width, .height = height, .rgba = rgba };
}

fn readAudio(pool: *const Pool, request: V, result: V) !Audio {
    if (result != .object or result.object.count() != 3) return error.InvalidAudioFields;
    const data = j.get(result, "pcm") orelse return error.InvalidAudioFields;
    const channels = try j.number(j.get(result, "channels") orelse return error.InvalidAudioFields);
    const latency = try j.number(j.get(result, "latency") orelse return error.InvalidAudioFields);
    if (channels <= 0 or channels > std.math.maxInt(u16) / 4) return error.InvalidChannels;
    if (latency < 0 or latency > 9007199254740991) return error.InvalidLatency;
    const rate = try size(request, "rate");
    const frames = try size(request, "frames");
    const pcm = pool.data(data) orelse return error.ExpectedPCM;
    if (pcm.len != @as(usize, frames) * @as(usize, @intCast(channels)) * 4) return error.InvalidPCMLength;
    return .{ .channels = @intCast(channels), .rate = rate, .frames = frames, .latency = latency, .pcm = pcm };
}

fn unpack(pool: *const Pool, transport: S, request: V, result: V, split: bool, tile: ?Extent, player: bool) !Raw {
    if (eq(transport, "image")) return .{ .image = try readImage(pool, request, result, tile, player) };
    if (eq(transport, "audio")) return .{ .audio = try readAudio(pool, request, result) };
    if (eq(transport, "av")) {
        const choice = if (split) j.get(request, "signal") else null;
        const signal = if (choice) |v| try j.text(v) else "both";
        const image = eq(signal, "image") or eq(signal, "both");
        const audio = eq(signal, "audio") or eq(signal, "both");
        if (!image and !audio) return error.InvalidSignalSelector;
        if (result != .object or result.object.count() != @as(usize, @intFromBool(image)) + @as(usize, @intFromBool(audio))) return error.InvalidAVFields;
        return .{
            .image = if (image) try readImage(pool, request, j.get(result, "image") orelse return error.InvalidAVFields, tile, player) else null,
            .audio = if (audio) try readAudio(pool, request, j.get(result, "audio") orelse return error.InvalidAVFields) else null,
        };
    }
    if (eq(transport, "bytes")) return .{ .bytes = pool.data(result) orelse return error.ExpectedBytes };
    if (eq(transport, "value")) {
        if (result != .object and result != .array) return error.InvalidProjection;
        try pool.requireJson(result);
    } else if (!eq(transport, "opaque")) return error.UnsupportedTransport;
    return .{};
}

/// Check the original projection before it can be consumed by another plugin.
/// Only a validated raster is eligible for independent pixel storage.
pub fn check(pool: *const Pool, transport: S, request: V, result: V, tile: ?Extent) !?V {
    // A native AV projection has already normalized its own request schema.
    const raw = try unpack(pool, transport, request, result, true, tile, false);
    if (raw.image == null) return null;
    return if (eq(transport, "av")) try j.field(result, "image") else result;
}

pub fn present(a: A, pool: *const Pool, transport: S, request: V, result: V) !V {
    return presentRaw(a, pool, transport, request, result, null);
}

// Mirror the SDK simulator's summaries. Never expose a pool token or a native
// handle, and never wait on an opaque resource just to describe it.
fn summary(a: A, pool: *const Pool, value: V) !V {
    switch (value) {
        .number_string => switch (pool.lookup(value) orelse return error.NonJsonPluginResult) {
            .bytes => |bytes| {
                var hash: [32]u8 = undefined;
                std.crypto.hash.sha2.Sha256.hash(bytes, &hash, .{});
                const digest = try a.dupe(u8, &std.fmt.bytesToHex(hash, .lower));
                return j.obj(a, .{ .bytes = j.int(@intCast(bytes.len)), .sha256 = j.string(digest) });
            },
            .resource => |r| {
                const cost = if (std.math.cast(i64, r.cost)) |n| j.int(n) else V{ .number_string = try a.print("{d}", .{r.cost}) };
                return j.obj(a, .{ .resource = j.string(r.name), .cost = cost });
            },
        },
        .object => {
            var out = try j.copy(a, value);
            for (out.object.values()) |*v| v.* = try summary(a, pool, v.*);
            return out;
        },
        .array => |array| {
            var out = try std.json.Array.initCapacity(a, array.items.len);
            for (array.items) |item| out.appendAssumeCapacity(try summary(a, pool, item));
            return .{ .array = out };
        },
        else => return value,
    }
}

/// A non-null destination borrows the request buffers instead of encoding them.
pub fn presentRaw(a: A, pool: *const Pool, transport: S, request: V, result: V, raw: ?*Raw) !V {
    return presentOutput(a, pool, transport, request, result, raw, false, null);
}

/// Only the source format can opt in to AV selection. A player or editor
/// emitting AV does not own the source's request fields.
pub fn presentOutput(a: A, pool: *const Pool, transport: S, request: V, result: V, raw: ?*Raw, split: bool, tile: ?Extent) !V {
    return terminal(a, pool, transport, request, result, raw, split, tile, false, .{});
}

pub fn terminal(a: A, pool: *const Pool, transport: S, request: V, result: V, raw: ?*Raw, split: bool, tile: ?Extent, player: bool, codecs: Codecs) !V {
    if (raw) |dest| dest.deinit();
    var media = try unpack(pool, transport, request, result, split, tile, player);
    var out = try j.obj(a, .{ .transport = j.string(transport), .request = request });
    if (eq(transport, "value")) try out.object.put(a, "value", result);
    if (eq(transport, "opaque")) try out.object.put(a, "summary", try summary(a, pool, result));
    if (media.bytes) |bytes| {
        if (raw == null) try out.object.put(a, "bytes", try base64(a, bytes));
    }
    if (media.image) |img| {
        try out.object.put(a, "width", j.int(img.width));
        try out.object.put(a, "height", j.int(img.height));
        if (raw == null) try out.object.put(a, "image", try codecs.image(a, img));
    }
    if (media.audio) |sound| {
        // Check samples once at the terminal, including raw desktop playback.
        const samples = std.mem.bytesAsSlice(u32, sound.pcm);
        for (samples) |bits| {
            const sample: f32 = @bitCast(std.mem.littleToNative(u32, bits));
            if (!std.math.isFinite(sample)) return error.NonFinitePCM;
        }
        try out.object.put(a, "channels", j.int(sound.channels));
        try out.object.put(a, "latency", j.int(sound.latency));
        if (raw == null) try out.object.put(a, "audio", try codecs.audio(a, sound));
    }
    if (raw) |dest| {
        media.stamp = dest.stamp;
        dest.* = media;
    }
    return out;
}

pub fn base64(a: A, bytes: S) !V {
    const encoder = std.base64.standard.Encoder;
    const buf = try a.alloc(u8, encoder.calcSize(bytes.len));
    // Twelve input bytes form four independent Base64 quads. Leave the
    // final short load and RFC 4648 padding to the standard implementation.
    var i: usize = 0;
    var o: usize = 0;
    const Lane = @Vector(16, u8);
    const Shift = @Vector(16, u3);
    const right: Shift = .{ 2, 4, 6, 0, 2, 4, 6, 0, 2, 4, 6, 0, 2, 4, 6, 0 };
    const left: Shift = .{ 0, 4, 2, 0, 0, 4, 2, 0, 0, 4, 2, 0, 0, 4, 2, 0 };
    const upper: Lane = .{ 0, 48, 60, 0, 0, 48, 60, 0, 0, 48, 60, 0, 0, 48, 60, 0 };
    const lower: Lane = .{ 63, 15, 3, 63, 63, 15, 3, 63, 63, 15, 3, 63, 63, 15, 3, 63 };
    while (i + 16 <= bytes.len) : (i += 12) {
        const input: Lane = bytes[i..][0..16].*;
        const A0 = @shuffle(u8, input, undefined, @Vector(16, i32){ 0, 0, 1, 2, 3, 3, 4, 5, 6, 6, 7, 8, 9, 9, 10, 11 });
        const B0 = @shuffle(u8, input, undefined, @Vector(16, i32){ 0, 1, 2, 2, 3, 4, 5, 5, 6, 7, 8, 8, 9, 10, 11, 11 });
        const ix = ((A0 << left) & upper) | ((B0 >> right) & lower);
        var delta = @select(u8, ix < @as(Lane, @splat(26)), @as(Lane, @splat(65)), @as(Lane, @splat(71)));
        delta = @select(u8, ix >= @as(Lane, @splat(52)), @as(Lane, @splat(252)), delta);
        delta = @select(u8, ix == @as(Lane, @splat(62)), @as(Lane, @splat(237)), delta);
        delta = @select(u8, ix == @as(Lane, @splat(63)), @as(Lane, @splat(240)), delta);
        buf[o..][0..16].* = ix +% delta;
        o += 16;
    }
    _ = encoder.encode(buf[o..], bytes[i..]);
    return j.string(buf);
}

test {
    _ = @import("media_test.zig");
}

test "viewer layout fills missing dimensions without widening the projection request" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const base = try j.obj(a, .{ .width = j.int(18), .column = j.int(4) });
    const options = try j.obj(a, .{ .height = j.int(3), .rate = j.int(22050) });
    const image = try outputRequest(a, base, options, "image");
    try std.testing.expectEqual(@as(usize, 2), base.object.count());
    try std.testing.expectEqual(@as(usize, 3), image.object.count());
    try std.testing.expectEqual(18, try size(image, "width"));
    try std.testing.expectEqual(3, try size(image, "height"));
    const sound = try outputRequest(a, base, options, "audio");
    try std.testing.expect(j.get(sound, "height") == null);
    try std.testing.expectEqual(22050, try size(sound, "rate"));
    try std.testing.expectEqual(2048, try size(sound, "frames"));
    const too_large = try j.obj(a, .{ .height = j.int(1 << 25) });
    try std.testing.expectError(error.InvalidRequestSize, outputRequest(a, base, too_large, "image"));
}

test "wire Base64 matches standard encoding at vector and padding boundaries" {
    const t = std.testing;
    var input: [1025]u8 = undefined;
    var prng = std.Random.DefaultPrng.init(3384);
    prng.random().bytes(&input);
    const encoder = std.base64.standard.Encoder;
    var expected: [encoder.calcSize(input.len)]u8 = undefined;
    for (0..input.len + 1) |n| {
        const bytes = input[0..n];
        const actual = try base64(t.allocator, bytes);
        defer t.allocator.free(actual.string);
        try t.expectEqualSlices(u8, encoder.encode(&expected, bytes), actual.string);
    }
}
