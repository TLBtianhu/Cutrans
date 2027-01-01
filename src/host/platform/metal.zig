//! Optional image delivery from an already completed Metal command chain.
//! The player owns the colour conversion. A retained frame depends solely on
//! the system texture, never the player module, evaluation arena or UI.
const std = @import("std");
const builtin = @import("builtin");
const c = std.c;
const Object = *anyopaque;
const delivery = @import("../delivery/device.zig");
const Rect = delivery.Rect;

const metal = delivery.Backend{
    .name = "metal",
    .tag = "ct.metal.display",
    .inspect = inspect,
    .retain = retain,
    .release = release,
    .copy = readback,
};
pub const backends: []const *const delivery.Backend = &.{&metal};
pub const display: ?*const delivery.Backend = &metal;

// Bind the system runtime on first use only. In particular the headless
// application and its tests need no UI, Objective-C headers or Apple SDK.
const Runtime = struct {
    sel_registerName: *const fn ([*:0]const u8) callconv(.c) Object,
    objc_msgSend: *const fn () callconv(.c) void,
    objc_retain: *const fn (Object) callconv(.c) Object,
    objc_release: *const fn (Object) callconv(.c) void,
    objc_autoreleasePoolPush: *const fn () callconv(.c) ?Object,
    objc_autoreleasePoolPop: *const fn (?Object) callconv(.c) void,

    var mutex: std.Io.Mutex = .init;
    var shared: ?Runtime = null;

    fn load() !*const Runtime {
        if (builtin.os.tag != .macos) return error.MetalUnavailable;
        std.Io.Threaded.mutexLockUncancelable(&mutex);
        defer std.Io.Threaded.mutexUnlock(&mutex);
        if (shared) |*rt| return rt;
        const lib = c.dlopen("/usr/lib/libobjc.A.dylib", .{ .NOW = true }) orelse return error.MetalUnavailable;
        errdefer _ = c.dlclose(lib);
        var rt: Runtime = undefined;
        inline for (@typeInfo(Runtime).@"struct".field_names) |field| {
            const ptr = c.dlsym(lib, field) orelse return error.MetalUnavailable;
            @field(rt, field) = @ptrCast(@alignCast(ptr));
        }
        shared = rt;
        return &shared.?;
    }

    // objc_msgSend must use the exact, non-variadic prototype on arm64.
    fn send(rt: *const Runtime, comptime R: type, target: Object, name: [:0]const u8, args: anytype) R {
        const params = [_]type{ Object, Object } ++ @typeInfo(@TypeOf(args)).@"struct".field_types;
        const F = @Fn(params, &@splat(.{}), R, .{ .@"callconv" = .c });
        const call: *const F = @ptrCast(rt.objc_msgSend);
        return @call(.auto, call, .{ target, rt.sel_registerName(name) } ++ args);
    }
};

const Size = extern struct { x: usize, y: usize, z: usize };
const Region = extern struct { origin: Size, size: Size };
const zero: usize = 0;
const rgba8_unorm = 70;
const bgra8_unorm = 80;

fn inspect(handle: Object, bounds: Rect) !delivery.Info {
    const rt = try Runtime.load();
    const format = rt.send(usize, handle, "pixelFormat", .{});
    const usage = rt.send(usize, handle, "usage", .{});
    if ((format != rgba8_unorm and format != bgra8_unorm) or
        rt.send(usize, handle, "textureType", .{}) != 2 or
        rt.send(usize, handle, "mipmapLevelCount", .{}) != 1 or
        rt.send(usize, handle, "storageMode", .{}) > 2 or
        rt.send(bool, handle, "isFramebufferOnly", .{}) or
        (usage != 0 and usage & 1 == 0)) return error.IncompatibleMetalTexture;
    if (rt.send(usize, handle, "width", .{}) != bounds.width or
        rt.send(usize, handle, "height", .{}) != bounds.height) return error.InvalidMetalDimensions;
    return .{
        .allocated = rt.send(usize, handle, "allocatedSize", .{}),
        .format = if (format == bgra8_unorm) .premultiplied_bgra else .premultiplied_rgba,
    };
}

// Successful inspection publishes the immutable runtime before the first
// retain. libobjc stays loaded for the lifetime of retained textures.
fn retain(handle: Object) void {
    _ = Runtime.shared.?.objc_retain(handle);
}

fn release(handle: Object) void {
    Runtime.shared.?.objc_release(handle);
}

fn readback(handle: Object, rect: Rect, dst: []u8) !usize {
    const rt = &Runtime.shared.?;
    const pool = rt.objc_autoreleasePoolPush();
    defer rt.objc_autoreleasePoolPop(pool);
    const region = Region{
        .origin = .{ .x = rect.x, .y = rect.y, .z = 0 },
        .size = .{ .x = rect.width, .y = rect.height, .z = 1 },
    };
    if (rt.send(usize, handle, "storageMode", .{}) != 0) return blit(rt, handle, dst, region);
    rt.send(void, handle, "getBytes:bytesPerRow:fromRegion:mipmapLevel:", .{ dst.ptr, region.size.x * 4, region, zero });
    return 0;
}

fn blit(rt: *const Runtime, handle: Object, dst: []u8, region: Region) !usize {
    const device = rt.send(Object, handle, "device", .{});
    const size = region.size;
    const row = size.x * 4;
    const pitch = std.mem.alignForward(usize, row, 256);
    const page = std.heap.pageSize();
    // Import complete VM pages only. Narrow rows and suballocations need
    // aligned staging. The shared destination outlives this submission.
    const direct: ?Object = if (row == pitch and @intFromPtr(dst.ptr) % page == 0 and dst.len % page == 0)
        rt.send(?Object, device, "newBufferWithBytesNoCopy:length:options:deallocator:", .{ dst.ptr, dst.len, zero, @as(?Object, null) })
    else
        null;
    const buffer = direct orelse rt.send(?Object, device, "newBufferWithLength:options:", .{ pitch * size.y, zero }) orelse return error.MetalReadbackAllocation;
    defer rt.objc_release(buffer);
    const queue = rt.send(?Object, device, "newCommandQueue", .{}) orelse return error.MetalReadbackQueue;
    defer rt.objc_release(queue);
    const cmd = rt.send(?Object, queue, "commandBuffer", .{}) orelse return error.MetalReadbackCommands;
    const copy = rt.send(?Object, cmd, "blitCommandEncoder", .{}) orelse return error.MetalReadbackEncoder;
    rt.send(void, copy, "copyFromTexture:sourceSlice:sourceLevel:sourceOrigin:sourceSize:toBuffer:destinationOffset:destinationBytesPerRow:destinationBytesPerImage:", .{
        handle, zero, zero, region.origin, size, buffer, zero, pitch, zero,
    });
    rt.send(void, copy, "endEncoding", .{});
    rt.send(void, cmd, "commit", .{});
    rt.send(void, cmd, "waitUntilCompleted", .{});
    if (rt.send(usize, cmd, "status", .{}) != 4) return error.MetalReadbackFailed;
    if (direct == null) {
        const src = rt.send(?[*]const u8, buffer, "contents", .{}) orelse return error.MetalReadbackFailed;
        for (0..size.y) |y| @memcpy(dst[y * row ..][0..row], src[y * pitch ..][0..row]);
        return pitch * size.y;
    }
    return 0;
}
