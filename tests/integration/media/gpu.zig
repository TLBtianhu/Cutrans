//! Run via gpu.py. One non-native backend exercises the host contract on
//! every platform. On macOS an ARC fixture submits real Metal work.
const std = @import("std");
const host = @import("host");
const media = host.media;
const device = media.device;
const stats = media.storage.stats;
const bridge = host.Bridge;
const t = std.testing;

const Cpu = struct {
    pixels: [8]u8 = .{ 9, 8, 7, 0, 1, 2, 3, 127 },
    waits: usize = 0,
    leases: usize = 0,
    releases: usize = 0,
    transfers: usize = 0,
    damaged: bool = false,

    const backend = device.Backend{
        .name = "memory",
        .tag = "test.memory",
        .inspect = inspect,
        .retain = retain,
        .release = release,
        .copy = copy,
    };
    const other = device.Backend{
        .name = "other",
        .tag = "test.other",
        .inspect = inspect,
        .retain = retain,
        .release = release,
        .copy = copy,
    };
    fn cast(p: *anyopaque) *Cpu {
        return @ptrCast(@alignCast(p));
    }
    fn inspect(p: *anyopaque, r: device.Rect) !device.Info {
        if (cast(p).waits != 1) return error.NotReady;
        if (r.width != 2 or r.height != 1) return error.InvalidImageSize;
        return .{ .allocated = 0, .format = .rgba };
    }
    fn retain(p: *anyopaque) void {
        _ = stats();
        cast(p).leases += 1;
    }
    fn release(p: *anyopaque) void {
        _ = stats();
        cast(p).leases -= 1;
    }
    fn wait(p: ?*anyopaque) callconv(.c) void {
        cast(p.?).waits += 1;
    }
    fn drop(p: ?*anyopaque) callconv(.c) void {
        cast(p.?).releases += 1;
    }
    fn copy(p: *anyopaque, r: device.Rect, dst: []u8) !usize {
        const self = cast(p);
        self.transfers += 1;
        if (self.damaged) return error.DeviceLost;
        @memcpy(dst, self.pixels[4 * r.x ..][0..dst.len]);
        return 0;
    }
};

fn convert(dst: []u8, src: []const u8) void {
    @memcpy(dst, src);
    for (std.mem.bytesAsSlice([4]u8, dst)) |*px| std.mem.swap(u8, &px[0], &px[2]);
}

fn cpuProbe() !void {
    var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const before = stats();
    var pool: bridge.Pool = .{};
    defer pool.deinit();
    var probe = Cpu{};
    const resource = try pool.own(a, Cpu.backend.tag, &probe, 8, Cpu.drop, Cpu.wait);
    const registry = &.{ &Cpu.other, &Cpu.backend };
    try t.expectError(error.InvalidResourceType, device.fromResource(resource, 2, 1));
    try t.expectError(error.InvalidResourceType, device.open(&.{&Cpu.other}, resource, 2, 1));
    try t.expectError(error.InvalidImageSize, device.open(registry, resource, 0, 1));
    try t.expectEqual(0, probe.waits);
    try t.expectError(error.InvalidImageSize, device.open(registry, resource, 3, 1));
    const tex = try device.open(registry, resource, 2, 1);
    try t.expectEqual(1, probe.waits);
    try t.expectEqual(8, tex.cost());
    try t.expect(tex.displayHandle(Cpu.backend.tag) == null);
    try t.expect(tex.displayHandle("ct.metal.display") == null);
    const image = media.Image{ .width = 2, .height = 1, .texture = tex };
    var main = try image.owned();
    var mirror = try image.owned();
    try t.expectEqual(main.block.?, mirror.block.?);
    try t.expectEqualStrings("memory", main.backend());
    // Equal pointers from different backends must not alias.
    const alternate = try pool.own(a, Cpu.other.tag, &probe, 0, Cpu.drop, null);
    const different = try media.Block.fromTexture(try device.open(registry, alternate, 2, 1));
    try t.expect(different != main.block.?);
    try t.expectEqual(2, probe.leases);
    different.release();
    pool.deinit();
    try t.expectEqual(2, probe.releases);
    try t.expectEqual(1, probe.leases);
    const invalid = device.Rect{ .x = 2, .width = 1, .height = 1 };
    try t.expectError(error.InvalidImageRegion, main.cpuRegion(invalid));
    try t.expectError(error.InvalidImageRegion, tex.readback(tex.bounds, &.{}));
    try t.expectEqual(0, probe.transfers);
    probe.damaged = true;
    try t.expectError(error.DeviceLost, main.prepare(convert));
    try t.expectEqual(before.readbackBytes, stats().readbackBytes);
    try t.expectEqual(before.displayBytes, stats().displayBytes);
    probe.damaged = false;
    try main.prepare(convert);
    try mirror.prepare(convert);
    try t.expectEqual(main.display().ptr, mirror.display().ptr);
    try t.expectEqualSlices(u8, &.{ 7, 8, 9, 0, 3, 2, 1, 127 }, main.display());
    try t.expectEqual(before.displayBytes + std.heap.pageSize(), stats().displayBytes);
    const lease = try main.cpuRegion(.{ .x = 1, .width = 1, .height = 1 });
    try t.expectEqual(2, probe.transfers);
    try t.expectEqual(before.conversions + 1, stats().conversions);
    main.release();
    mirror.release();
    try t.expectEqual(before.displayBytes, stats().displayBytes);
    try t.expectEqual(1, probe.leases);
    try t.expectEqualSlices(u8, &probe.pixels, lease.image.rgba);
    lease.release();
    try t.expectEqual(0, probe.leases);
    try t.expectEqual(before.liveBytes, stats().liveBytes);
    // Ordinary CPU pixels must stay on their original page during a read.
    const raw = media.Image{ .width = 2, .height = 1, .rgba = &probe.pixels };
    var cpu = try raw.owned();
    try cpu.prepare(convert);
    try t.expectEqualStrings("cpu", cpu.backend());
    try t.expectError(error.InvalidImageRegion, cpu.cpuRegion(invalid));
    const cpu_read = try cpu.cpu();
    try t.expectEqual(cpu.rgba.ptr, cpu_read.image.rgba.ptr);
    const count = stats().readbacks;
    cpu.release();
    try t.expectEqual(before.displayBytes, stats().displayBytes);
    try t.expectEqualSlices(u8, &probe.pixels, cpu_read.image.rgba);
    cpu_read.release();
    try t.expectEqual(count, stats().readbacks);
    try t.expectEqual(before.liveBytes, stats().liveBytes);
}

test "host dispatch, fence, alias isolation, CPU fallback and independent last reader" {
    try cpuProbe();
}

// Compile the whole portable path into a real object, including failing
// lookup through the target's platform table, without linking a GPU library.
export fn gpuCpuProbe() c_int {
    cpuProbe() catch return 1;
    return 0;
}

const Counts = extern struct {
    device_borrows: u32,
    waits: u32,
    waited_commands: u32,
    releases: u32,
    drained: u32,
    displays: u32,
};

extern fn gpuCounts() Counts;
extern fn gpuRender() void;
extern fn gpuPlay() void;
const V = std.json.Value;
const width = 337;
const height = 193;
const area = device.Rect{ .x = 29, .y = 35, .width = 171, .height = 117 };
const contained = device.Rect{ .x = 43, .y = 50, .width = 49, .height = 31 };

fn noRead(_: *anyopaque, _: i64, _: V) anyerror!V {
    return error.UnexpectedRead;
}

fn expected(r: device.Rect, bytes: []const u8) !void {
    try t.expectEqual(try r.byteCount(), bytes.len);
    for (std.mem.bytesAsSlice([4]u8, bytes), 0..) |pixel, offset| {
        const i = (r.y + offset / r.width) * width + r.x + offset % r.width;
        const alpha: u32 = if (i % 37 < 20) 255 else @intCast(i % 256);
        try t.expectEqual(alpha, pixel[3]);
        inline for (.{ 1, 7, 17 }, 0..) |factor, k| {
            const byte = (i * factor) % 256;
            const encoded = (byte * alpha + 127) / 255;
            const channel = if (alpha == 0) 0 else (encoded * 255 + alpha / 2) / alpha;
            try t.expectEqual(channel, pixel[k]);
        }
    }
}

fn metal(mode: i64, unused: bool) !void {
    const start = stats();
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var pool: bridge.Pool = .{};
    defer pool.deinit();
    const ctx = bridge.Context{ .user = &pool, .read = noRead, .pool = &pool };
    var request: V = .{ .object = .empty };
    try request.object.put(a, "width", .{ .integer = width });
    try request.object.put(a, "height", .{ .integer = height });
    const projection = bridge.invoke(a, ctx, @ptrCast(&gpuRender), "ct_render", .{ .integer = mode }, request, null, .null);
    if (unused) {
        if (mode == 4) try t.expectError(error.PluginFailed, projection) else _ = try projection;
        pool.deinit();
        const counts = gpuCounts();
        try t.expectEqual(0, counts.waits);
        try t.expectEqual(2, counts.releases);
        try t.expectEqual(2, counts.drained);
        try t.expectEqual(0, counts.displays);
        try t.expectEqual(start.liveBytes, stats().liveBytes);
        std.debug.print("\n{s} waits={d} release={d} drained={d}\n", .{ if (mode == 4) "failed" else "unused", counts.waits, counts.releases, counts.drained });
        return;
    }
    const token = try projection;
    try t.expectEqual(0, gpuCounts().waits);
    const output = try bridge.invoke(a, ctx, @ptrCast(&gpuPlay), "ct_play", token, request, null, .null);
    try t.expectError(error.ExpectedRGBA, media.check(&pool, "image", request, output, null));
    var raw = media.Raw{};
    _ = try media.terminal(a, &pool, "image", request, output, &raw, false, null, true, .{});
    try raw.detach(a, &pool);
    var image = raw.image.?;
    const twin = try image.owned();
    const another = try media.Block.fromTexture(image.texture.?);
    try t.expectEqual(image.block.?, another);
    another.release();
    pool.deinit();
    const counts = gpuCounts();
    try t.expectEqual(1, counts.device_borrows);
    try t.expectEqual(1, counts.waits);
    try t.expectEqual(2, counts.waited_commands);
    try t.expectEqual(2, counts.releases);
    try t.expectEqual(2, counts.drained);
    try t.expectEqual(1, counts.displays);
    try image.prepare(convert);
    try t.expectEqualStrings("metal", image.backend());
    try t.expect(image.texture.?.displayHandle("ct.metal.display") != null);
    try t.expect(image.texture.?.displayHandle("other") == null);
    try t.expectEqual(start.readbacks, stats().readbacks);
    try t.expectEqual(start.displayBytes, stats().displayBytes);
    try t.expectEqual(start.textureBytes + image.cost(), stats().textureBytes);
    const crop = try image.cpuRegion(area);
    const sub = try twin.cpuRegion(contained);
    try t.expectEqual(crop.image.rgba.ptr, sub.image.rgba.ptr);
    try t.expectEqual(area, sub.plane.?.rect);
    try expected(area, crop.image.rgba);
    try t.expectEqual(start.readbacks + 1, stats().readbacks);
    try t.expectEqual(start.readbackPayloadBytes + try area.byteCount(), stats().readbackPayloadBytes);
    const staged = if (mode & 2 == 0) 0 else 768 * @as(usize, area.height);
    try t.expectEqual(start.readbackStagingBytes + staged, stats().readbackStagingBytes);
    crop.release();
    sub.release();
    const all = try image.cpu();
    try expected(image.texture.?.bounds, all.image.rgba);
    const repeat = try twin.cpuRegion(area);
    try t.expectEqual(all.image.rgba.ptr, repeat.image.rgba.ptr);
    repeat.release();
    try t.expectEqual(start.readbacks + 2, stats().readbacks);
    try t.expectEqual(start.readbackPayloadBytes + try area.byteCount() + width * height * 4, stats().readbackPayloadBytes);
    const total_staged = staged + if (mode & 2 == 0) @as(usize, 0) else 1536 * height;
    try t.expectEqual(start.readbackStagingBytes + total_staged, stats().readbackStagingBytes);
    raw.deinit();
    twin.release();
    try t.expect(stats().textureBytes > start.textureBytes);
    try expected(image.texture.?.bounds, all.image.rgba);
    all.release();
    try t.expectEqual(start.liveBytes, stats().liveBytes);
    try t.expectEqual(start.blocks, stats().blocks);
    std.debug.print("\nmetal mode={d} borrows={d} waits={d} commands={d} release={d} drained={d} readbacks={d} bytes={d} staging={d} liveDelta={d}\n", .{ mode, counts.device_borrows, counts.waits, counts.waited_commands, counts.releases, counts.drained, stats().readbacks - start.readbacks, stats().readbackPayloadBytes - start.readbackPayloadBytes, total_staged, stats().liveBytes - start.liveBytes });
}

test "Metal via ABI 46, two queues, two orders, shared and private, unused and failed" {
    if (@import("builtin").os.tag != .macos) return error.SkipZigTest;
    for (0..4) |mode| try metal(@intCast(mode), false);
    try metal(0, true);
    try metal(4, true);
}
