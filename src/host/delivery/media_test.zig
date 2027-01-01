const std = @import("std");
const t = std.testing;
const j = @import("../values.zig");
const media = @import("media.zig");
const Pool = @import("../execution/bridge_pool.zig").Pool;

// Encoded bytes and validation live in tests/system/codec37.zig, exercised with
// real CTIs. These tests intentionally load no services into the runtime.
test "AV without encoders on the desktop preserves stereo sample order, levels and latency" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var pool: Pool = .{};
    defer pool.deinit();
    const request = try j.obj(a, .{ .width = j.int(1), .height = j.int(1), .rate = j.int(48000), .frames = j.int(2) });
    const rgba = "\xf0\x80\x00\x40";
    const image = try pool.putBytes(a, rgba);
    const samples = [_]f32{ 1.5, -0.125, -2.25, 0.0 };
    const pcm = std.mem.asBytes(&samples);
    const audio = try j.obj(a, .{ .pcm = try pool.putBytes(a, pcm), .channels = j.int(2), .latency = j.int(37) });
    const av = try j.obj(a, .{ .image = image, .audio = audio });
    var dest: media.Raw = .{};
    const meta = try media.presentRaw(a, &pool, "av", request, av, &dest);
    try t.expect(j.get(meta, "image") == null and j.get(meta, "audio") == null);
    try t.expect(dest.image.?.rgba.ptr == rgba.ptr and dest.audio.?.pcm.ptr == pcm.ptr);
    try t.expectEqual(37, dest.audio.?.latency);
    try t.expectEqual(2, (try j.field(meta, "channels")).integer);
    try t.expectEqual(37, (try j.field(meta, "latency")).integer);
    try t.expectError(error.MissingService, media.present(a, &pool, "av", request, av));
}

test "invalid shape rejected before downstream reads and invalid samples before playback" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var pool: Pool = .{};
    defer pool.deinit();
    var request = try j.obj(a, .{ .width = j.int(1), .height = j.int(1), .rate = j.int(44100), .frames = j.int(1) });
    const buffer = try pool.putBytes(a, "\x00\x00\x80\x7f");
    var sound = try j.obj(a, .{ .pcm = buffer, .channels = j.int(1), .latency = j.int(0) });
    const av = try j.obj(a, .{ .image = buffer, .audio = sound, .extra = j.int(1) });
    try t.expectError(error.InvalidAVFields, media.check(&pool, "av", request, av, null));
    try t.expectError(error.InvalidRGBALength, media.check(&pool, "image", request, try pool.putBytes(a, "123"), null));
    try t.expectError(error.ExpectedRGBA, media.check(&pool, "image", request, j.string("abcd"), null));
    try t.expectError(error.NonFinitePCM, media.present(a, &pool, "audio", request, sound));
    var dest: media.Raw = .{};
    try t.expectError(error.NonFinitePCM, media.presentRaw(a, &pool, "audio", request, sound, &dest));
    try t.expect(dest.audio == null);
    try sound.object.put(a, "pcm", try pool.putBytes(a, "\x00\x00\x00\x00"));
    try request.object.put(a, "rate", j.int(2147483647));
    try t.expectError(error.MissingService, media.present(a, &pool, "audio", request, sound));
    try sound.object.put(a, "channels", j.int(2));
    try t.expectError(error.InvalidPCMLength, media.check(&pool, "audio", request, sound, null));
    try sound.object.put(a, "channels", j.int(16384));
    try t.expectError(error.InvalidChannels, media.check(&pool, "audio", request, sound, null));
    try sound.object.put(a, "channels", j.int(1));
    try sound.object.put(a, "latency", j.int(-1));
    try t.expectError(error.InvalidLatency, media.check(&pool, "audio", request, sound, null));
    try sound.object.put(a, "extra", j.int(1));
    try t.expectError(error.InvalidAudioFields, media.check(&pool, "audio", request, sound, null));
}

test "binary projection leaves cannot escape a value terminal" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var pool: Pool = .{};
    defer pool.deinit();
    const bytes = try pool.putBytes(a, "\x00\xff\x17");
    const plain = try media.present(a, &pool, "bytes", j.empty, bytes);
    try t.expectEqualStrings("AP8X", try j.str(plain, "bytes"));
    var handle: u8 = 0;
    const resource = try pool.own(a, "surface", &handle, 133, null, null);
    var list = std.json.Array.init(a);
    try list.append(try pool.put(a, .{ .resource = resource }));
    const value = try j.obj(a, .{ .sample = bytes, .layers = j.V{ .array = list } });
    try t.expectError(error.NonJsonPluginResult, media.present(a, &pool, "value", j.empty, value));
    try t.expectError(error.ExpectedBytes, media.check(&pool, "bytes", j.empty, j.string("AP8X"), null));
    const opaque_reply = try media.present(a, &pool, "opaque", j.empty, value);
    try pool.requireJson(opaque_reply);
    try t.expect(j.get(opaque_reply, "value") == null);
    const summary = try j.field(opaque_reply, "summary");
    const sample = try j.field(summary, "sample");
    try t.expectEqual(3, (try j.field(sample, "bytes")).integer);
    try t.expectEqualStrings("cdae1c2a30b0153245a2f77f33edc28e40519a03be15bd74f59c0517ed069917", try j.str(sample, "sha256"));
    const desc = (try j.list(try j.field(summary, "layers")))[0];
    try t.expectEqualStrings("surface", try j.str(desc, "resource"));
    try t.expectEqual(133, (try j.field(desc, "cost")).integer);
    try t.expect(pool.data(try j.field(value, "sample")) != null);
}

test "only a native raster declaring an integer region can return compact pixels" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var pool: Pool = .{};
    defer pool.deinit();
    const i = try j.obj(a, .{ .type = j.string("integer") });
    const spec = try j.obj(a, .{
        .type = j.string("object"),
        .fields = try j.obj(a, .{ .x = i, .y = i, .width = i, .height = i }),
    });
    const schema = try j.obj(a, .{ .fields = try j.obj(a, .{ .region = spec }) });
    const fmt = try j.obj(a, .{ .present = j.string("image"), .request = schema });
    const custom = try j.obj(a, .{ .present = j.string("opaque"), .request = schema });
    var area = try j.obj(a, .{ .x = j.int(2), .y = j.int(1), .width = j.int(0), .height = j.int(1) });
    const request = try j.obj(a, .{ .width = j.int(4), .height = j.int(3), .region = area });
    const full = try pool.putBytes(a, &@as([48]u8, @splat(0)));
    const strip = try pool.putBytes(a, &@as([8]u8, @splat(0)));
    const tile = try media.region(fmt, request);
    try t.expectEqual(@as(u32, 2), tile.?.width);
    try t.expectEqual(@as(u32, 1), tile.?.height);
    try t.expect((try media.check(&pool, "image", request, full, tile)).?.number_string.ptr == full.number_string.ptr);
    try t.expect((try media.check(&pool, "image", request, strip, tile)).?.number_string.ptr == strip.number_string.ptr);
    try t.expectError(error.InvalidRGBALength, media.check(&pool, "image", request, try pool.putBytes(a, "abcd"), tile));
    try t.expectError(error.InvalidRGBALength, media.check(&pool, "image", request, strip, try media.region(custom, request)));
    var dest: media.Raw = .{};
    const meta = try media.presentOutput(a, &pool, "image", request, strip, &dest, false, tile);
    try t.expectEqual(2, try j.number(try j.field(meta, "width")));
    try t.expectEqual(1, try j.number(try j.field(meta, "height")));
    try area.object.put(a, "width", j.int(3));
    try t.expectError(error.InvalidImageRegion, media.region(fmt, request));
}
