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
    message: [4096]u8 = @splat(0),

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

    pub fn detail(self: *Runtime, err: anyerror) Str {
        if (err == error.OpenLibrary or err == error.MissingSymbol or err == error.OpenFramework)
            if (loader.detail()) |msg| return msg;
        return if (self.message[0] != 0) std.mem.sliceTo(&self.message, 0) else @errorName(err);
    }

    // The backend checks bitcode, target triple, data layout and CT ABI
    // signatures. Inspection never loads or executes plugin machine code.
    pub fn inspect(self: *Runtime, a: Allocator, src: Source) !Str {
        if (src.code.len == 0) return "";
        const names = try std.heap.c_allocator.alloc(u8, @max(65536, src.code.len * 4));
        defer std.heap.c_allocator.free(names);
        self.message[0] = 0;
        if (self.inspect_ir(src.ir(), names.ptr, names.len, &self.message, self.message.len) != 1)
            return error.InvalidBitcode;
        return a.dupe(u8, std.mem.sliceTo(names, 0));
    }

    // Sources are the transitive link closure in dependency order with the
    // main module last. Ordinary requires dependencies do not enter this key.
    pub fn load(self: *Runtime, dir: Str, sources: []const Source) !*Image {
        self.message[0] = 0;
        var arena = std.heap.ArenaAllocator.init(std.heap.c_allocator);
        defer arena.deinit();
        const tmp = arena.allocator();
        var frameworks: std.ArrayList(Handle) = .empty;
        errdefer frameworks.deinit(heap);
        errdefer for (frameworks.items) |handle| {
            loader.close(handle);
        };
        var h = Sha256.init(.{});
        h.update("Cutrans/ABI46/LLVM\x00");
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
        const path = try tmp.printSentinel("{s}/{x}{s}", .{ dir, h.finalResult(), target_info.extension }, 0);
        const stamp = try tmp.printSentinel("{s}.sha256", .{path}, 0);
        _ = verifiedDigest(path, stamp) catch {
            try self.build(tmp, path, stamp, sources);
        };
        const image = try heap.create(Image);
        errdefer heap.destroy(image);
        image.* = .{ .library = try loader.open(path, true), .frameworks = frameworks };
        return image;
    }

    fn build(self: *Runtime, tmp: Allocator, path: Path, stamp: Path, sources: []const Source) !void {
        const count = sources.len - 1;
        const imports = try tmp.alloc(IR, count);
        for (sources[0..count], imports) |lib, *out| out.* = lib.ir();
        const obj = try temporary(tmp, path);
        defer _ = c.unlink(obj);
        const image = try temporary(tmp, path);
        defer _ = c.unlink(image);
        const mark = try temporary(tmp, stamp);
        defer _ = c.unlink(mark);
        if (self.compile(sources[count].ir(), imports.ptr, count, obj, &self.message, self.message.len) != 1)
            return error.CompileFailed;
        if (self.link(obj, image, &self.message, self.message.len) != 1) return error.LinkFailed;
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
