//! Repository transport, chunk verification and bounded decompression.
//! Threads share counters and the cancellation flag, not arenas or files.
const std = @import("std");
const builtin = @import("builtin");
const j = @import("../values.zig");
const wire = @import("download_wire.zig");
const digest = @import("../environment/assets.zig").digest;
const cwd = std.Io.Dir.cwd;
const heap = std.heap.c_allocator;
const S = j.S;
const V = j.V;
const A = j.A;
const Atomic = std.atomic.Value;
pub const max_part = 32 * 1024 * 1024;
pub const metadata_limit = 16 * 1024 * 1024;

pub fn sha(s: S) !S {
    if (s.len != 64) return error.InvalidDigest;
    for (s) |ch| if (!std.ascii.isDigit(ch) and (ch < 'a' or ch > 'f')) return error.InvalidDigest;
    return s;
}

pub fn sizeOf(row: V, key: S) !usize {
    const n = try j.number(try j.field(row, key));
    return if (n < 0) error.InvalidSize else @intCast(n);
}

const BCount = if (builtin.os.tag == .macos) u32 else c_ulong;
const Space = extern struct {
    block: c_ulong,
    fragment: c_ulong,
    blocks: BCount,
    free: BCount,
    avail: BCount,
    tail: [32]c_ulong,
};
extern "c" fn statvfs(path: [*:0]const u8, data: *Space) c_int;

pub fn checkSpace(home: S, need: usize) !void {
    const path = try heap.dupeSentinel(u8, home, 0);
    defer heap.free(path);
    var stat: Space = undefined;
    if (statvfs(path, &stat) != 0) return error.StorageUnavailable;
    if ((need +| (need / 20)) > stat.fragment *| @as(usize, stat.avail)) return error.NotEnoughSpace;
}

pub fn resolve(a: A, source: S) !S {
    const value = std.mem.trimEnd(u8, std.mem.trim(u8, source, &std.ascii.whitespace), "/");
    if (value.len == 0 or std.mem.findScalar(u8, value, 0) != null) return error.InvalidRepositorySource;
    if (std.fs.path.isAbsolute(value) or std.mem.startsWith(u8, value, "https://") or std.mem.startsWith(u8, value, "http://")) return value;
    inline for (.{ "hf:", "hf-mirror:", "ms:" }, .{ "huggingface.co", "hf-mirror.com", "www.modelscope.cn" }, .{ "main", "main", "master" }) |prefix, site, branch| {
        if (std.mem.startsWith(u8, value, prefix)) return a.print("https://{s}/datasets/{s}/resolve/{s}", .{ site, value[prefix.len..], branch });
    }
    return error.InvalidRepositorySource;
}

pub const Source = struct {
    io: std.Io,
    sources: []const S,
    downloads: S,
    cancelled: Atomic(bool) = .init(false),
    bytes: Atomic(usize) = .init(0),
    total: Atomic(usize) = .init(0),

    pub fn check(s: *Source) !void {
        if (s.cancelled.load(.acquire)) return error.Cancelled;
    }

    pub fn fetch(s: *Source, base: S, path: S, start: usize, sink: *anyopaque, write: *const fn (*anyopaque, S) anyerror!void) !void {
        try s.check();
        const url = try heap.print("{s}/{s}", .{ base, path });
        defer heap.free(url);
        if (!std.fs.path.isAbsolute(base)) return wire.fetch(url, start, &s.cancelled, sink, write);
        const file = try cwd().openFile(s.io, url, .{ .follow_symlinks = false });
        defer file.close(s.io);
        if ((try file.stat(s.io)).kind != .file) return error.ExpectedRegularFile;
        var buf: [65536]u8 = undefined;
        var pos = start;
        while (true) {
            try s.check();
            const n = try file.readPositionalAll(s.io, &buf, pos);
            if (n == 0) break;
            try write(sink, buf[0..n]);
            pos += n;
        }
    }
    const Body = struct {
        bytes: std.ArrayList(u8) = .empty,
        fn write(raw: *anyopaque, piece: S) !void {
            const b: *Body = @ptrCast(@alignCast(raw));
            if (piece.len > metadata_limit - b.bytes.items.len) return error.MetadataTooLarge;
            try b.bytes.appendSlice(heap, piece);
        }
    };
    pub fn json(s: *Source, a: A, base: S, path: S, expected: ?S) !V {
        var b: Body = .{};
        defer b.bytes.deinit(heap);
        try s.fetch(base, path, 0, &b, Body.write);
        if (expected) |sum| if (!j.eq(sum, &digest(b.bytes.items))) return error.MetadataMismatch;
        return std.json.parseFromSliceLeaky(V, a, b.bytes.items, .{ .allocate = .alloc_always });
    }
    /// A valid prefix remains available after cancellation or a lost connection.
    /// A corrupt completed chunk must never be reused, even from a disk cache.
    fn fetchPart(s: *Source, part: Part) !void {
        const disk = try part.disk(heap, s.downloads);
        defer heap.free(disk);
        const remote = try heap.print("objects/{s}/{s}", .{ part.object[0..2], part.object });
        defer heap.free(remote);
        const file = try openPartial(s.io, disk);
        defer file.close(s.io);
        var w = Writer{ .s = s, .file = file, .limit = part.bytes, .pos = @intCast((try file.stat(s.io)).size) };
        if (w.pos > part.bytes) {
            try file.setLength(s.io, 0);
            w.pos = 0;
        }
        _ = s.bytes.fetchAdd(w.pos, .monotonic);
        var high: usize = w.pos;
        var failed: usize = 0;
        var last: anyerror = error.UnavailableObject;
        while (failed < 4) {
            try s.check();
            failed += 1;
            for (s.sources) |base| {
                if (w.pos < part.bytes) {
                    s.fetch(base, remote, w.pos, &w, Writer.write) catch |err| switch (err) {
                        error.Cancelled, error.NoSpaceLeft, error.OutOfMemory => return err,
                        error.RangeUnavailable, error.ObjectTooLong => {
                            try w.restart();
                            last = err;
                            continue;
                        },
                        else => last = err,
                    };
                }
                if (w.pos != part.bytes) {
                    if (w.pos > high) {
                        high = w.pos;
                        failed = 0;
                    }
                    continue;
                }
                const bytes = try heap.alloc(u8, part.bytes);
                defer heap.free(bytes);
                if (try file.readPositionalAll(s.io, bytes, 0) == bytes.len and j.eq(part.object, &digest(bytes))) {
                    try file.sync(s.io);
                    return;
                }
                last = error.PartDigestMismatch;
                try w.restart();
            }
            if (failed < 4) try std.Io.sleep(s.io, .fromMilliseconds(@as(i64, 35) << @intCast(failed)), .awake);
        }
        return last;
    }

    fn openPartial(io: std.Io, path: S) !std.Io.File {
        const file = cwd().createFile(io, path, .{ .read = true, .exclusive = true, .lock = .exclusive, .lock_nonblocking = true }) catch |err| {
            if (err != error.PathAlreadyExists) return err;
            const known = try cwd().openFile(io, path, .{ .mode = .read_write, .follow_symlinks = false, .lock = .exclusive, .lock_nonblocking = true });
            errdefer known.close(io);
            if ((try known.stat(io)).kind != .file) return error.ExpectedRegularFile;
            return known;
        };
        return file;
    }
    const Writer = struct {
        s: *Source,
        file: std.Io.File,
        limit: usize,
        pos: usize,
        fn write(raw: *anyopaque, piece: S) !void {
            const w: *Writer = @ptrCast(@alignCast(raw));
            try w.s.check();
            if (piece.len > w.limit - w.pos) return error.ObjectTooLong;
            try w.file.writePositionalAll(w.s.io, piece, w.pos);
            w.pos += piece.len;
            _ = w.s.bytes.fetchAdd(piece.len, .monotonic);
        }
        fn restart(w: *Writer) !void {
            try w.file.setLength(w.s.io, 0);
            _ = w.s.bytes.fetchSub(w.pos, .monotonic);
            w.pos = 0;
        }
    };

    const Batch = struct {
        src: *Source,
        list: []const Part,
        next: Atomic(usize) = .init(0),
        stop: Atomic(bool) = .init(false),
        failure: ?anyerror = null,
        fn run(b: *Batch) void {
            while (!b.stop.load(.acquire)) {
                const i = b.next.fetchAdd(1, .monotonic);
                if (i >= b.list.len) return;
                b.src.fetchPart(b.list[i]) catch |err| {
                    if (!b.stop.swap(true, .acq_rel)) b.failure = err;
                    return;
                };
            }
        }
    };
    pub fn get(s: *Source, list: []const Part) !void {
        if (list.len == 0) return;
        var batch = Batch{ .src = s, .list = list };
        var threads: [3]std.Thread = undefined;
        var n: usize = 0;
        while (n < @min(3, list.len - 1)) : (n += 1)
            threads[n] = std.Thread.spawn(.{}, Batch.run, .{&batch}) catch break;
        batch.run();
        for (threads[0..n]) |t| t.join();
        if (batch.failure) |err| return err;
    }
};

pub const Part = struct {
    object: S,
    codec: enum { raw, xz },
    size: usize,
    bytes: usize,
    pub fn parse(v: V) !Part {
        const size = try sizeOf(v, "size");
        const bytes = try sizeOf(v, "bytes");
        const codec = try j.str(v, "codec");
        if (size > max_part or bytes > max_part) return error.InvalidPartSize;
        if (j.eq(codec, "raw") and size != bytes) return error.InvalidPartSize;
        return .{ .object = try sha(try j.str(v, "object")), .size = size, .bytes = bytes, .codec = if (j.eq(codec, "raw")) .raw else if (j.eq(codec, "xz")) .xz else return error.UnsupportedCodec };
    }
    pub fn disk(p: Part, a: A, base: S) !S {
        return a.print("{s}/{s}.part", .{ base, p.object });
    }
    pub fn append(p: Part, io: std.Io, base: S, file: std.Io.File, h: *std.crypto.hash.sha2.Sha256) !void {
        const path = try p.disk(heap, base);
        defer heap.free(path);
        const raw = try cwd().readFileAlloc(io, path, heap, .limited(max_part));
        defer heap.free(raw);
        if (raw.len != p.bytes or !j.eq(&digest(raw), p.object)) return error.PartDigestMismatch;
        const data = if (p.codec == .xz) try unpack(raw, p.size) else raw;
        defer if (p.codec == .xz) heap.free(data);
        try file.writeStreamingAll(io, data);
        h.update(data);
    }
};

/// Keep the distribution independent of a package manager or an xz executable.
fn unpack(raw: S, size: usize) ![]u8 {
    const name = if (builtin.os.tag == .macos) "/usr/lib/liblzma.5.dylib" else "liblzma.so.5";
    const lib = std.c.dlopen(name, .{ .NOW = true }) orelse return error.NoXzDecoder;
    defer _ = std.c.dlclose(lib);
    const Decode = *const fn (*u64, u32, ?*anyopaque, [*]const u8, *usize, usize, [*]u8, *usize, usize) callconv(.c) c_int;
    const decode: Decode = @ptrCast(@alignCast(std.c.dlsym(lib, "lzma_stream_buffer_decode") orelse return error.NoXzDecoder));
    const bytes = try heap.alloc(u8, size);
    errdefer heap.free(bytes);
    var mem: u64 = 128 * 1024 * 1024;
    var i: usize = 0;
    var n: usize = 0;
    if (decode(&mem, 0, null, raw.ptr, &i, raw.len, bytes.ptr, &n, size) != 0 or n != size or i != raw.len) return error.InvalidXzData;
    return bytes;
}
