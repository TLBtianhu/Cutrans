// The runtime owns LLVM and the native linker. No SDK or compiler is needed
// on the user's machine. The four function signatures mirror Backend.h.
const std = @import("std");
const loader = @import("../platform/loader.zig");
const target_info = @import("../platform/target.zig");
const c = std.c;
const Allocator = std.mem.Allocator;
const Str = []const u8;
const Path = [:0]const u8;
const Handle = loader.Handle;
const lookup = loader.lookup;
const Sha256 = std.crypto.hash.sha2.Sha256;
const heap = std.heap.c_allocator;
pub const Digest = [Sha256.digest_length]u8;
const sync = std.Io.Threaded.global_single_threaded.io();

// Inspection, compilation and error reporting are synchronous on one worker.
// Shared compiler handles must not carry the last error of a different worker.
threadlocal var message: [4096]u8 = @splat(0);

// LLVM uses a private context and target machine per compilation. The native
// linker already serializes its own global state (tools/build/link.cpp).
// A process only has to serialize publication for the *same* cache image.
// Waiters verify the finished image, or retry after a failed build.
const Publication = struct {
    key: Digest,
    next: ?*Publication = null,

    var mutex: std.Io.Mutex = .init;
    var changed: std.Io.Condition = .init;
    var active: ?*Publication = null;

    fn enter(p: *Publication) void {
        mutex.lockUncancelable(sync);
        defer mutex.unlock(sync);
        while (true) {
            var cursor = active;
            while (cursor) |other| : (cursor = other.next) {
                if (std.mem.eql(u8, &p.key, &other.key)) break;
            } else break;
            changed.waitUncancelable(sync, &mutex);
        }
        p.next = active;
        active = p;
    }

    fn leave(p: *Publication) void {
        mutex.lockUncancelable(sync);
        defer mutex.unlock(sync);
        var cursor = &active;
        while (cursor.*.? != p) cursor = &cursor.*.?.next;
        cursor.* = p.next;
        changed.broadcast(sync);
    }
};

const Timing = struct {
    enabled: bool,
    compiled: u64 = 0,
    linked: u64 = 0,

    fn now(t: Timing) u64 {
        return if (t.enabled) @intCast(std.Io.Timestamp.now(sync, .awake).toNanoseconds()) else 0;
    }
};
const IR = extern struct {
    data: [*]const u8,
    size: usize,
};
pub const Source = struct {
    digest: Digest,
    code: Str,
    frameworks: []const Str,

    fn ir(s: Source) IR {
        return .{ .data = s.code.ptr, .size = s.code.len };
    }
};

/// A cached instance may still need a destructor after its registry, arena
/// and compiler are gone. Keep the loaded code and its imports independent.
pub const Image = struct {
    refs: std.atomic.Value(usize) = .init(1),
    library: Handle,
    frameworks: std.ArrayList(Handle),
    imports: std.ArrayList(*Image) = .empty,

    pub fn symbol(self: *const Image, name: Path) !*const anyopaque {
        return lookup(self.library, *const anyopaque, name) orelse error.MissingSymbol;
    }

    /// Called only on the owning registry's evaluation lane. Only declared
    /// direct dependencies can be added, so this graph has no cycles.
    pub fn bind(self: *Image, dependency: *Image) !void {
        if (self == dependency or std.mem.findScalar(*Image, self.imports.items, dependency) != null) return;
        try self.imports.append(heap, dependency);
        dependency.retain();
    }

    pub fn retain(self: *Image) void {
        _ = self.refs.fetchAdd(1, .monotonic);
    }

    pub fn release(self: *Image) void {
        if (self.refs.fetchSub(1, .acq_rel) != 1) return;
        loader.close(self.library);
        for (self.frameworks.items) |handle| loader.close(handle);
        self.frameworks.deinit(heap);
        for (self.imports.items) |dependency| dependency.release();
        self.imports.deinit(heap);
        heap.destroy(self);
    }
};

pub const Runtime = struct {
    library: Handle,
    digest: Digest,
    version: Str,
    inspect_ir: *const fn (IR, [*]u8, usize, [*]u8, usize) callconv(.c) c_int,
    compile: *const fn (IR, [*]const IR, usize, [*:0]const u8, [*]u8, usize) callconv(.c) c_int,
    link: *const fn ([*:0]const u8, [*:0]const u8, [*]u8, usize) callconv(.c) c_int,

    pub fn init(path: Path) !Runtime {
        const stamp = try std.heap.c_allocator.printSentinel("{s}.sha256", .{path}, 0);
        defer std.heap.c_allocator.free(stamp);
        const digest = try verifiedDigest(path, stamp);
        const handle = try loader.open(path, false);
        errdefer loader.close(handle);
        const version = lookup(handle, *const fn () callconv(.c) ?[*:0]const u8, "ct30_version") orelse return error.MissingBackendFunction;
        const target = version() orelse return error.NoNativeTarget;
        if (target[0] == 0) return error.NoNativeTarget;
        return .{
            .library = handle,
            .digest = digest,
            .version = std.mem.span(target),
            .inspect_ir = lookup(handle, @FieldType(Runtime, "inspect_ir"), "ct30_inspect") orelse return error.MissingBackendFunction,
            .compile = lookup(handle, @FieldType(Runtime, "compile"), "ct30_compile") orelse return error.MissingBackendFunction,
            .link = lookup(handle, @FieldType(Runtime, "link"), "ct30_dylib") orelse return error.MissingBackendFunction,
        };
    }

    pub fn deinit(self: *Runtime) void {
        loader.close(self.library);
    }

    pub fn detail(_: *Runtime, err: anyerror) Str {
        if (err == error.OpenLibrary or err == error.MissingSymbol or err == error.OpenFramework)
            if (loader.detail()) |msg| return msg;
        return if (message[0] != 0) std.mem.sliceTo(&message, 0) else @errorName(err);
    }

    // The backend checks bitcode, target triple, data layout and CT ABI
    // signatures. Inspection never loads or executes plugin machine code.
    pub fn inspect(self: *Runtime, a: Allocator, src: Source) !Str {
        if (src.code.len == 0) return "";
        const names = try std.heap.c_allocator.alloc(u8, @max(65536, src.code.len * 4));
        defer std.heap.c_allocator.free(names);
        message[0] = 0;
        if (self.inspect_ir(src.ir(), names.ptr, names.len, &message, message.len) != 1)
            return error.InvalidBitcode;
        return a.dupe(u8, std.mem.sliceTo(names, 0));
    }

    // Sources are the transitive link closure in dependency order with the
    // main module last. Ordinary requires dependencies do not enter this key.
    pub fn load(self: *Runtime, dir: Str, sources: []const Source) !*Image {
        message[0] = 0;
        var timing = Timing{ .enabled = if (c.getenv("CUTRANS_MEDIA_TIMING")) |v| std.mem.eql(u8, std.mem.span(v), "1") else false };
        const begin = timing.now();
        var arena = std.heap.ArenaAllocator.init(std.heap.c_allocator);
        defer arena.deinit();
        const tmp = arena.allocator();
        var frameworks: std.ArrayList(Handle) = .empty;
        errdefer frameworks.deinit(heap);
        errdefer for (frameworks.items) |handle| {
            loader.close(handle);
        };
        var h = Sha256.init(.{});
        h.update("Cutrans/ABI49/LLVM\x00");
        h.update(&self.digest);
        h.update(self.version);
        h.update(&.{0});
        for (sources) |src| {
            h.update(&src.digest);
            for (src.frameworks) |name| {
                try frameworks.ensureUnusedCapacity(heap, 1);
                const handle = try loader.framework(tmp, name);
                frameworks.appendAssumeCapacity(handle);
            }
        }
        const key = h.finalResult();
        const path = try tmp.printSentinel("{s}/{x}{s}", .{ dir, key, target_info.extension }, 0);
        const stamp = try tmp.printSentinel("{s}.sha256", .{path}, 0);
        const ready = timing.now();
        // Cached readers take no publication lock. A miss is rechecked
        // after joining, in case another observer was building the image.
        var hit = true;
        var waited: u64 = 0;
        var building: u64 = 0;
        _ = verifiedDigest(path, stamp) catch {
            var ticket = Publication{ .key = key };
            const wait_start = timing.now();
            ticket.enter();
            defer ticket.leave();
            waited = timing.now() -| wait_start;
            _ = verifiedDigest(path, stamp) catch {
                hit = false;
                building = timing.now();
                try self.build(tmp, path, stamp, sources, &timing);
            };
        };
        const loaded = timing.now();
        const image = try heap.create(Image);
        errdefer heap.destroy(image);
        image.* = .{ .library = try loader.open(path, true), .frameworks = frameworks };
        if (timing.enabled) {
            const end = timing.now();
            std.debug.print("CT_NATIVE {{\"digest\":\"{x}\",\"hit\":{},\"begin_ns\":{d},\"setup_ns\":{d},\"wait_ns\":{d},\"verify_ns\":{d},\"compile_ns\":{d},\"link_ns\":{d},\"publish_ns\":{d},\"open_ns\":{d},\"total_ns\":{d}}}\n", .{
                sources[sources.len - 1].digest, hit,                              begin,                                   ready -| begin, waited,       (if (hit) loaded else building) -| ready -| waited,
                timing.compiled -| building,     timing.linked -| timing.compiled, if (hit) 0 else loaded -| timing.linked, end -| loaded,  end -| begin,
            });
        }
        return image;
    }

    fn build(self: *Runtime, tmp: Allocator, path: Path, stamp: Path, sources: []const Source, timing: *Timing) !void {
        const count = sources.len - 1;
        const imports = try tmp.alloc(IR, count);
        for (sources[0..count], imports) |lib, *out| out.* = lib.ir();
        const obj = try temporary(tmp, path);
        defer _ = c.unlink(obj);
        const image = try temporary(tmp, path);
        defer _ = c.unlink(image);
        const mark = try temporary(tmp, stamp);
        defer _ = c.unlink(mark);
        if (self.compile(sources[count].ir(), imports.ptr, count, obj, &message, message.len) != 1)
            return error.CompileFailed;
        timing.compiled = timing.now();
        if (self.link(obj, image, &message, message.len) != 1) return error.LinkFailed;
        timing.linked = timing.now();
        const hex = std.fmt.bytesToHex(try fileDigest(image), .lower);
        const file = c.fopen(mark, "wb") orelse return error.WriteCache;
        const n = c.fwrite(&hex, 1, hex.len, file);
        if (c.fclose(file) != 0 or n != hex.len) return error.WriteCache;
        // Publish complete files only. A crash between renames leaves a
        // cache miss rather than loading a partial image on the next start.
        if (c.rename(image, path) != 0 or c.rename(mark, stamp) != 0) return error.PublishCache;
    }
};

extern "c" fn mkstemp(template: [*:0]u8) c_int;

fn temporary(tmp: Allocator, base: Str) !Path {
    const path = try tmp.printSentinel("{s}.XXXXXX", .{base}, 0);
    const fd = mkstemp(path);
    if (fd < 0) return error.CreateCacheFile;
    _ = c.close(fd);
    return path;
}

fn fileDigest(path: Path) !Digest {
    const fd = c.open(path, .{});
    if (fd < 0) return error.ReadLibrary;
    defer _ = c.close(fd);
    var h = Sha256.init(.{});
    var buf: [65536]u8 = undefined;
    while (true) {
        const n = c.read(fd, &buf, buf.len);
        if (n < 0) return error.ReadLibrary;
        if (n == 0) break;
        h.update(buf[0..@intCast(n)]);
    }
    return h.finalResult();
}

fn verifiedDigest(path: Path, stamp: Path) !Digest {
    const file = c.fopen(stamp, "rb") orelse return error.MissingLibraryDigest;
    defer _ = c.fclose(file);
    var buf: [65]u8 = undefined;
    const n = c.fread(&buf, 1, buf.len, file);
    if (n < 64 or (n > 64 and !std.ascii.isWhitespace(buf[64]))) return error.InvalidLibraryDigest;
    const digest = try fileDigest(path);
    if (!std.mem.eql(u8, &std.fmt.bytesToHex(digest, .lower), buf[0..64])) return error.LibraryDigestMismatch;
    return digest;
}
