//! Test-only instrumented replica of the build 86 direct loop vs the 0.38 LLVM provider.
//! The input and each decoded output are independently checked by png35.py.
const std = @import("std");
const host = @import("host");
const media = host.media;
const stream = @import("stream");
const A = std.mem.Allocator;

fn now(clock: std.c.clockid_t) u64 {
    var t: std.c.timespec = undefined;
    if (std.c.clock_gettime(clock, &t) != 0) unreachable;
    return @as(u64, @intCast(t.sec)) * std.time.ns_per_s + @as(u64, @intCast(t.nsec));
}

fn chunkStart(w: *std.Io.Writer, tag: *const [4]u8) !usize {
    const start = w.end;
    try w.writeInt(u32, 0, .big);
    try w.writeAll(tag);
    return start;
}
fn chunkEnd(w: *std.Io.Writer, start: usize) !void {
    const length = w.end - start - 8;
    if (length > std.math.maxInt(i32)) return error.PngChunkTooLarge;
    std.mem.writeInt(u32, w.buffer[start..][0..4], @intCast(length), .big);
    const crc = stream.checksum(w.buffer[start + 4 .. w.end]);
    try w.writeInt(u32, crc, .big);
}
fn oldPng(a: A, img: media.Image) ![]const u8 {
    const t0 = now(.MONOTONIC);
    const temp = std.heap.page_allocator;
    var bin = try std.Io.Writer.Allocating.initCapacity(temp, 4096);
    defer bin.deinit();
    const w = &bin.writer;
    try w.writeAll("\x89PNG\r\n\x1a\n");
    const header = try chunkStart(w, "IHDR");
    try w.writeInt(u32, img.width, .big);
    try w.writeInt(u32, img.height, .big);
    try w.writeAll(&.{ 8, 6, 0, 0, 0 });
    try chunkEnd(w, header);
    const data = try chunkStart(w, "IDAT");
    {
        var blocks: stream.Compressed = .{};
        defer blocks.deinit();
        try blocks.prepare(img.rgba, img.width * 4);
        try w.rebase(0, blocks.len + 16);
        try blocks.write(w);
    }
    try chunkEnd(w, data);
    try chunkEnd(w, try chunkStart(w, "IEND"));
    const t2 = now(.MONOTONIC);
    const text = (try media.base64(a, bin.written())).string;
    const t3 = now(.MONOTONIC);
    std.debug.print("CT_PNG {{\"w\":{d},\"h\":{d},\"png_bytes\":{d},\"encode_ns\":{d},\"base64_ns\":{d},\"total_ns\":{d}}}\n", .{ img.width, img.height, bin.written().len, t2 - t0, t3 - t2, t3 - t0 });
    return text;
}
pub fn main(init: std.process.Init) !void {
    const alloc = init.arena.allocator();
    const args = try init.minimal.args.toSlice(alloc);
    const w = try std.fmt.parseInt(u32, args[1], 10);
    const h = try std.fmt.parseInt(u32, args[2], 10);
    const reps = try std.fmt.parseInt(u32, args[3], 10);
    const dir = std.Io.Dir.cwd();
    var modules = try host.Modules.init(alloc, args[4], args[5]);
    defer modules.deinit();
    const archive = try dir.readFileAlloc(init.io, "ct.png.cti", alloc, .limited(8 << 20));
    _ = try modules.install(archive);
    var cache: host.services.Cache = .{};
    defer cache.deinit();
    var gate: std.Io.Mutex = .init;
    const codecs = media.Codecs{
        .modules = &modules,
        .shared = .{ .cache = &cache, .io = init.io, .gate = &gate },
    };
    const rgba = try dir.readFileAlloc(init.io, "kernel.rgba", alloc, .limited(128 << 20));
    if (rgba.len != w * h * 4) return error.DimensionMismatch;
    const img = media.Image{ .width = w, .height = h, .rgba = rgba };
    var hashes: [2]?[32]u8 = .{ null, null };
    for (0..reps + 1) |i| {
        for (0..2) |j| {
            var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
            defer arena.deinit();
            const a = arena.allocator();
            const k = (i + j) % 2;
            const cpu = now(.PROCESS_CPUTIME_ID);
            const encoded = if (k == 0) try oldPng(a, img) else (try codecs.image(a, img)).string;
            const used = now(.PROCESS_CPUTIME_ID) - cpu;
            std.debug.print("TAG {d} {d} {d}\n", .{ i, k, used });
            var hash: [32]u8 = undefined;
            std.crypto.hash.sha2.Sha256.hash(encoded, &hash, .{});
            if (hashes[k]) |old| {
                if (!std.mem.eql(u8, &old, &hash)) return error.UnstableResult;
            } else {
                hashes[k] = hash;
                try dir.writeFile(init.io, .{ .sub_path = if (k == 0) "old.b64" else "new.b64", .data = encoded });
            }
        }
    }
}
