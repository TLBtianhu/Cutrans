//! Split only the final wire image. Compression never touches graph state,
//! device resources, interactive selections or raw desktop frames.
const std = @import("std");
const builtin = @import("builtin");
const heap = std.heap.page_allocator;
const Writer = std.Io.Writer;
const flate = std.compress.flate;
const cap = 8;

extern fn dispatch_apply_f(iterations: usize, queue: ?*anyopaque, context: *anyopaque, work: *const fn (*anyopaque, usize) callconv(.c) void) void;

pub fn checksum(data: []const u8) u32 {
    // The macOS system library selects its hardware CRC routine at runtime.
    // Late binding keeps the encoder usable in host-independent Zig probes.
    if (builtin.os.tag == .macos and builtin.link_libc and data.len >= 16384 and data.len <= std.math.maxInt(c_uint)) {
        if (std.c.dlopen("/usr/lib/libz.1.dylib", .{ .NOW = true })) |lib| {
            defer _ = std.c.dlclose(lib);
            if (std.c.dlsym(lib, "crc32")) |fnptr| {
                const crc: *const fn (c_ulong, [*]const u8, c_uint) callconv(.c) c_ulong = @ptrCast(@alignCast(fnptr));
                return @truncate(crc(0, data.ptr, @intCast(data.len)));
            }
        }
    }
    return std.hash.Crc32.hash(data);
}

// Adler-32 over A followed by B. The low half accumulates byte values
// from one, the high half accumulates the running low half from zero.
fn append(a: u32, b: u32, len: usize) u32 {
    const p = 65521;
    const extra: u64 = (a & 65535) + p - 1;
    const lo = (extra + (b & 65535)) % p;
    const hi = ((a >> 16) + (b >> 16) + extra * (len % p)) % p;
    return @intCast(hi << 16 | lo);
}

// Compress.init returns a large value by copy. Even when the destination
// lives on the heap, its temporaries can exceed a dispatch worker's stack
// in Debug builds. Initialize on the calling thread before dispatching.
const Encoder = struct {
    window: [flate.max_window_len]u8,
    stream: flate.Compress,

    fn create(out: *Writer) !*Encoder {
        const encoder = try heap.create(Encoder);
        errdefer heap.destroy(encoder);
        encoder.stream = try .init(out, &encoder.window, .zlib, .fastest);
        return encoder;
    }
};

fn compress(stream: *flate.Compress, rgba: []const u8, stride: usize, last: bool) !u32 {
    var rows = std.mem.window(u8, rgba, stride, stride);
    while (rows.next()) |row| {
        try stream.writer.writeByte(0);
        try stream.writer.writeAll(row);
    }
    // Flush non-final bands on a byte boundary, without setting BFINAL.
    // Every new band starts with empty history, so references stay local.
    if (last) try stream.finish() else try stream.writer.flush();
    return stream.hasher.zlib.adler;
}

const Band = struct {
    rgba: []const u8,
    stride: usize,
    last: bool,
    out: Writer.Allocating,
    encoder: *Encoder,
    adler: anyerror!u32 = error.NoResult,

    fn run(ptr: *anyopaque, i: usize) callconv(.c) void {
        const bands: [*]Band = @ptrCast(@alignCast(ptr));
        const b = &bands[i];
        b.adler = compress(&b.encoder.stream, b.rgba, b.stride, b.last);
    }
};

var busy = std.atomic.Value(bool).init(false);

/// Keep only the pieces until the final size is known. The caller can
/// then assemble directly into its single, exactly sized transfer buffer.
pub const Compressed = struct {
    bands: [cap]Band = undefined,
    count: usize = 0,
    len: usize = 2,
    adler: u32 = 1,

    pub fn deinit(self: *Compressed) void {
        for (self.bands[0..self.count]) |*b| b.out.deinit();
        self.* = .{};
    }

    pub fn prepare(self: *Compressed, rgba: []const u8, stride: usize) !void {
        const rows = rgba.len / stride;
        const count = @min(cap, rows, (rgba.len + 2 * 1024 * 1024 - 1) / (2 * 1024 * 1024));
        const bands = &self.bands;
        defer for (bands[0..self.count]) |*b| heap.destroy(b.encoder);
        for (bands[0..count], 0..) |*b, i| {
            const part = rgba[(rows * i / count) * stride .. (rows * (i + 1) / count) * stride];
            b.* = .{ .rgba = part, .stride = stride, .last = i + 1 == count, .out = try .initCapacity(heap, @min(part.len + 65536, 16 * 1024 * 1024)), .encoder = undefined };
            errdefer b.out.deinit();
            b.encoder = try Encoder.create(&b.out.writer);
            self.count += 1;
        }
        // Only one image at a time may fan out, always using the shared
        // system pool. Later requests still produce identical serial bands.
        if (count > 1 and builtin.os.tag == .macos and builtin.link_libc and !busy.swap(true, .acquire)) {
            defer busy.store(false, .release);
            dispatch_apply_f(count, null, bands, Band.run);
        } else {
            for (0..count) |i| Band.run(bands, i);
        }

        for (bands[0..count]) |*b| {
            self.adler = append(self.adler, try b.adler, b.rgba.len + b.rgba.len / stride);
            self.len += b.out.written().len - 2;
        }
    }

    pub fn write(self: *Compressed, out: *Writer) !void {
        const bands = &self.bands;
        const count = self.count;
        // One zlib header, all DEFLATE blocks in row order, one footer.
        try out.rebase(0, self.len);
        for (bands[0..count], 0..) |*b, i| {
            const data = b.out.written();
            const start: usize = if (i == 0) 0 else 2;
            const end = if (b.last) data.len - 4 else data.len;
            try out.writeAll(data[start..end]);
        }
        try out.writeInt(u32, self.adler, .big);
    }
};

test "uneven bands form a single zlib stream with intact RGBA and empty row filters" {
    const t = std.testing;
    const stride = 1021 * 4;
    const src = try t.allocator.alloc(u8, stride * 519);
    defer t.allocator.free(src);
    var prng = std.Random.DefaultPrng.init(3385);
    prng.random().bytes(src);
    var out = Writer.Allocating.init(t.allocator);
    defer out.deinit();
    var blocks: Compressed = .{};
    defer blocks.deinit();
    try blocks.prepare(src, stride);
    try blocks.write(&out.writer);
    try t.expectEqual(blocks.len, out.written().len);
    try t.expectEqual(std.hash.Crc32.hash(out.written()), checksum(out.written()));
    var input = std.Io.Reader.fixed(out.written());
    const window = try t.allocator.alloc(u8, flate.max_window_len);
    defer t.allocator.free(window);
    var decoder = flate.Decompress.init(&input, .zlib, window);
    var rows = std.mem.window(u8, src, stride, stride);
    while (rows.next()) |row| {
        try t.expectEqual(0, try decoder.reader.takeByte());
        try t.expectEqualSlices(u8, row, try decoder.reader.take(stride));
    }
    try t.expectError(error.EndOfStream, decoder.reader.takeByte());
}
