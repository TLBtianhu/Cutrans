//! A terminal is borrowed until its evaluation pool drains. Once retained,
//! only host-owned operations and the native allocation survive. Never keep
//! plugin callbacks, a resource token or a borrowed producer in a frame.
const std = @import("std");
const Resource = @import("../execution/bridge_pool.zig").Resource;
const S = []const u8;

/// Top-left origin, in pixels of the full immutable texture.
pub const Rect = struct {
    x: u32 = 0,
    y: u32 = 0,
    width: u32,
    height: u32,

    pub fn contains(r: Rect, sub: Rect) bool {
        return sub.width != 0 and sub.height != 0 and
            sub.x >= r.x and sub.y >= r.y and
            @as(u64, sub.x) + sub.width <= @as(u64, r.x) + r.width and
            @as(u64, sub.y) + sub.height <= @as(u64, r.y) + r.height;
    }

    pub fn byteCount(r: Rect) !usize {
        const pixels = @as(u64, r.width) * r.height;
        if (pixels == 0 or pixels > std.math.maxInt(i32) / 4) return error.InvalidImageSize;
        return @intCast(pixels * 4);
    }
};

/// A backend is a table of host functions with process lifetime. The device
/// validates the actual allocation (including dimensions and pixel format).
/// retain/release are thread-safe. copy waits for its own transfer to finish,
/// writes only the requested rows and returns extra staging bytes, excluding
/// dst. Failed transfers must drain before returning the destination.
pub const Backend = struct {
    name: S,
    tag: S,
    inspect: *const fn (*anyopaque, Rect) anyerror!Info,
    retain: *const fn (*anyopaque) void,
    release: *const fn (*anyopaque) void,
    copy: *const fn (*anyopaque, Rect, []u8) anyerror!usize,
};

pub const Info = struct {
    allocated: usize,
    format: enum { rgba, premultiplied_rgba, premultiplied_bgra },
};

// Select native imports and display capabilities at build time. A CPU-only
// host accepts ordinary RGBA byte leaves without linking a device runtime.
const platform = switch (@import("builtin").os.tag) {
    .macos => @import("../platform/metal.zig"),
    else => struct {
        pub const backends: []const *const Backend = &.{};
        pub const display: ?*const Backend = null;
    },
};

pub fn fromResource(resource: *Resource, width: u32, height: u32) !Texture {
    return open(platform.backends, resource, width, height);
}

/// Resolve the exact transport before waiting. A failed match must not touch
/// the producer. Resource.handle consumes its one CPU fence, if present.
pub fn open(backends: []const *const Backend, resource: *Resource, width: u32, height: u32) !Texture {
    const bounds = Rect{ .width = width, .height = height };
    const minimum = try bounds.byteCount();
    for (backends) |backend| {
        if (!std.mem.eql(u8, resource.name, backend.tag)) continue;
        const handle = try resource.handle(backend.tag);
        var info = try backend.inspect(handle, bounds);
        // A texture view can report zero even when retaining the whole image.
        info.allocated = @max(info.allocated, minimum);
        return .{ .backend = backend, .handle = handle, .bounds = bounds, .info = info };
    }
    return error.InvalidResourceType;
}

pub const Texture = struct {
    backend: *const Backend,
    handle: *anyopaque,
    bounds: Rect,
    info: Info,

    // Native handle namespaces are local to a backend. The handle must
    // uniquely identify one immutable allocation while retained.
    pub const Key = struct { backend: *const Backend, handle: *anyopaque };

    pub fn key(self: Texture) Key {
        return .{ .backend = self.backend, .handle = self.handle };
    }

    pub fn retain(self: Texture) Texture {
        self.backend.retain(self.handle);
        return self;
    }

    pub fn release(self: Texture) void {
        self.backend.release(self.handle);
    }

    pub fn cost(self: Texture) usize {
        return self.info.allocated;
    }

    pub fn canDisplay(self: Texture) bool {
        return self.backend == platform.display;
    }

    pub fn displayHandle(self: Texture, tag: S) ?*anyopaque {
        if (!self.canDisplay() or !std.mem.eql(u8, self.backend.tag, tag)) return null;
        return self.handle;
    }

    /// Always deliver top-left, tightly packed straight-alpha RGBA8. Convert
    /// only the caller's destination, never the shared source.
    pub fn readback(self: Texture, rect: Rect, dst: []u8) !usize {
        if (!self.bounds.contains(rect) or dst.len != try rect.byteCount()) return error.InvalidImageRegion;
        const staging = try self.backend.copy(self.handle, rect, dst);
        switch (self.info.format) {
            .rgba => {},
            .premultiplied_rgba => straighten(dst, false),
            .premultiplied_bgra => straighten(dst, true),
        }
        return staging;
    }
};

fn straighten(dst: []u8, bgra: bool) void {
    // Most video pixels have full alpha. Check sixteen at once, so RGBA can
    // remain in the readback destination without another full-frame write.
    // The transport is little-endian. Mixed groups use the exact scalar rule.
    const Lane = @Vector(16, u8);
    var i: usize = 0;
    while (i + 64 <= dst.len) : (i += 64) {
        const bytes = dst[i..][0..64];
        const group = @as(*align(1) const @Vector(16, u32), @ptrCast(bytes)).*;
        if (@reduce(.And, group) >> 24 != 255) {
            straightTail(bytes, bgra);
            continue;
        }
        if (bgra) inline for (0..4) |j| {
            const lane = bytes[j * 16 ..][0..16];
            const v: Lane = lane.*;
            lane.* = @shuffle(u8, v, undefined, @Vector(16, i32){ 2, 1, 0, 3, 6, 5, 4, 7, 10, 9, 8, 11, 14, 13, 12, 15 });
        };
    }
    straightTail(dst[i..], bgra);
}

fn straightTail(dst: []u8, bgra: bool) void {
    for (std.mem.bytesAsSlice([4]u8, dst)) |*pixel| {
        if (bgra) std.mem.swap(u8, &pixel[0], &pixel[2]);
        const alpha: u32 = pixel[3];
        if (alpha == 255) continue;
        inline for (0..3) |k| {
            pixel[k] = if (alpha == 0) 0 else @intCast(@min(255, (@as(u32, pixel[k]) * 255 + alpha / 2) / alpha));
        }
    }
}

test "opaque fast path preserves every alpha and colour pair including odd edges" {
    const t = std.testing;
    const pixels = try t.allocator.alloc(u8, (256 * 256 + 19) * 4 + 1);
    defer t.allocator.free(pixels);
    const oracle = try t.allocator.alloc(u8, pixels.len - 1);
    defer t.allocator.free(oracle);
    const odd = pixels[1..];
    for ([_]bool{ false, true }) |bgra| {
        for (std.mem.bytesAsSlice([4]u8, odd), 0..) |*pixel, index| {
            const a: u8 = @truncate(index / 256);
            const v: u8 = @truncate(index);
            pixel.* = .{ v, v ^ 63, v ^ 127, a };
        }
        // End with one mixed block and an opaque tail.
        @memset(odd[256 * 256 * 4 ..], 255);
        odd[odd.len - 13] = 2;
        @memcpy(oracle, odd);
        straightTail(oracle, bgra);
        straighten(odd, bgra);
        try t.expectEqualSlices(u8, oracle, odd);
    }
}

test "premultiplied display bytes normalize order and alpha without bleeding through zero" {
    var sample = [_]u8{ 27, 60, 8, 255, 16, 27, 75, 128, 0, 0, 9, 0, 0, 1, 2, 1 };
    straighten(&sample, true);
    try std.testing.expectEqualSlices(u8, &.{ 8, 60, 27, 255, 149, 54, 32, 128, 0, 0, 0, 0, 255, 255, 0, 1 }, &sample);
}
