//! Exercise the real registered LLVM encoder services on raw in-memory fixtures.
const std = @import("std");
const t = std.testing;
const host = @import("host");
const j = host.j;
const media = host.media;

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    var mods = try host.Modules.init(a, args[1], args[2]);
    defer mods.deinit();
    var cache: host.services.Cache = .{};
    defer cache.deinit();
    var gate: std.Io.Mutex = .init;
    var reason: ?j.S = null;
    errdefer if (reason) |why| std.debug.print("{s}\n", .{why});
    const encoders = media.Codecs{
        .modules = &mods,
        .detail = &reason,
        .shared = .{ .cache = &cache, .io = init.io, .gate = &gate },
    };
    try t.expectError(error.MissingService, imageCheck(a, encoders));
    try t.expectEqualStrings(if (args.len == 7) "encode.png → demo.picture · MissingService" else "encode.png · MissingService", reason.?);
    try t.expectError(error.MissingService, avCheck(a, encoders));
    try t.expectEqualStrings(if (args.len == 7) "encode.wav → demo.wave · MissingService" else "encode.wav · MissingService", reason.?);
    if (args.len == 7) {
        // An explicit provider is missing. Do not silently switch to an
        // installed provider when it returns a different file representation.
        for (args[3..5]) |path| _ = try mods.install(try std.Io.Dir.cwd().readFileAlloc(init.io, path, a, .limited(8 << 20)));
        cache.deinit();
        try t.expectError(error.MissingService, imageCheck(a, encoders));
        try t.expectError(error.MissingService, avCheck(a, encoders));
    }
    const png = try std.Io.Dir.cwd().readFileAlloc(init.io, args[args.len - 2], a, .limited(8 << 20));
    const wav = try std.Io.Dir.cwd().readFileAlloc(init.io, args[args.len - 1], a, .limited(8 << 20));
    const chosen = try mods.install(png);
    cache.deinit();
    try imageCheck(a, encoders);
    try t.expectError(error.MissingService, avCheck(a, encoders));
    _ = try mods.install(wav);
    cache.deinit();
    try imageCheck(a, encoders);
    try avCheck(a, encoders);
    try t.expectError(error.PluginFailed, encoders.audio(a, .{
        .channels = 2,
        .rate = 2147483647,
        .frames = 1,
        .latency = 0,
        .pcm = &@as([8]u8, @splat(0)),
    }));
    try t.expectEqualStrings("encode.wav · WAV file exceeds RIFF size limits", reason.?);
    mods.drop(chosen);
    cache.deinit();
    try t.expectError(error.MissingService, imageCheck(a, encoders));
    try avCheck(a, encoders);
    _ = try mods.install(png);
    cache.deinit();
    try imageCheck(a, encoders);
    try avCheck(a, encoders);
    const local = media.Codecs{ .modules = &mods, .detail = &reason };
    try imageCheck(a, local);
    try avCheck(a, local);
    std.debug.print("service absence, install, removal, reload, PNG, WAV, overflow, exact PCM, shared and local calls passed\n", .{});
}

fn decode(a: j.A, reply: j.V, field: j.S) !j.S {
    const encoded = try j.str(reply, field);
    const decoder = std.base64.standard.Decoder;
    const data = try a.alloc(u8, try decoder.calcSizeForSlice(encoded));
    try decoder.decode(data, encoded);
    return data;
}

fn chunk(r: *std.Io.Reader, expected: j.S) !j.S {
    const length = try r.takeInt(u32, .big);
    const data = try r.take(length + 4);
    try t.expectEqualStrings(expected, data[0..4]);
    try t.expectEqual(std.hash.Crc32.hash(data), try r.takeInt(u32, .big));
    return data[4..];
}

fn imageCheck(a: j.A, encoders: media.Codecs) !void {
    const width = 259;
    const height = 131;
    const stride = width * 4;
    const rgba = try a.alloc(u8, stride * height);
    var random = std.Random.DefaultPrng.init(629);
    random.random().bytes(rgba);
    rgba[3] = 0;
    const reply = try j.obj(a, .{ .image = try encoders.image(a, .{ .width = width, .height = height, .rgba = rgba }) });
    var r = std.Io.Reader.fixed(try decode(a, reply, "image"));
    try t.expectEqualStrings("\x89PNG\r\n\x1a\n", try r.take(8));
    const header = try chunk(&r, "IHDR");
    try t.expectEqual(width, std.mem.readInt(u32, header[0..4], .big));
    try t.expectEqual(height, std.mem.readInt(u32, header[4..8], .big));
    try t.expectEqualSlices(u8, &.{ 8, 6, 0, 0, 0 }, header[8..]);
    var data = std.Io.Reader.fixed(try chunk(&r, "IDAT"));
    const flate = std.compress.flate;
    var z = flate.Decompress.init(&data, .zlib, try a.alloc(u8, flate.max_window_len));
    for (0..height) |row| {
        try t.expectEqual(0, try z.reader.takeByte());
        try t.expectEqualSlices(u8, rgba[row * stride ..][0..stride], try z.reader.take(stride));
    }
    try t.expectError(error.EndOfStream, z.reader.takeByte());
    try t.expectEqual(0, (try chunk(&r, "IEND")).len);
    try t.expectError(error.EndOfStream, r.takeByte());
}

fn avCheck(a: j.A, encoders: media.Codecs) !void {
    const samples = [_]f32{ 1.5, -0.125, -2.25, 0.0 };
    const pcm = std.mem.asBytes(&samples);
    const reply = try j.obj(a, .{ .audio = try encoders.audio(a, .{
        .channels = 2,
        .rate = 48000,
        .frames = 2,
        .latency = 37,
        .pcm = pcm,
    }) });
    const file = try decode(a, reply, "audio");
    try t.expectEqualStrings("RIFF", file[0..4]);
    try t.expectEqual(file.len - 8, std.mem.readInt(u32, file[4..8], .little));
    try t.expectEqualStrings("WAVEfmt ", file[8..16]);
    try t.expectEqual(3, std.mem.readInt(u16, file[20..22], .little));
    try t.expectEqual(2, std.mem.readInt(u16, file[22..24], .little));
    try t.expectEqual(48000, std.mem.readInt(u32, file[24..28], .little));
    try t.expectEqual(384000, std.mem.readInt(u32, file[28..32], .little));
    try t.expectEqualStrings("fact", file[38..42]);
    try t.expectEqual(2, std.mem.readInt(u32, file[46..50], .little));
    try t.expectEqualStrings("data", file[50..54]);
    try t.expectEqual(pcm.len, std.mem.readInt(u32, file[54..58], .little));
    try t.expectEqualSlices(u8, pcm, file[58..]);
}
