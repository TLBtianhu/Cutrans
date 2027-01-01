//! Immutable pixel storage. One owner per backing allocation, independent of
//! graph, request, history and canvas lifetimes. Per-consumer budgets govern
//! admission only. Process totals count the physical planes once.
const std = @import("std");
const accounting = @import("../execution/memory.zig");
const Budget = accounting.Budget;
const outputs = @import("../execution/storage.zig").outputs;
const Texture = @import("device.zig").Texture;
pub const Rect = @import("device.zig").Rect;
const heap = std.heap.c_allocator;
const pages = std.heap.page_allocator;
const Plane = []align(16) u8;
pub const Convert = *const fn ([]u8, []const u8) void;

pub const Stats = struct {
    blocks: usize = 0,
    rgbaBytes: usize = 0,
    textureBytes: usize = 0,
    displayBytes: usize = 0,
    readbackBytes: usize = 0,
    readbackBudgetBytes: usize = readback_limit,
    cachedReadbackBytes: usize = 0,
    liveBytes: usize = 0,
    peakBytes: usize = 0,
    readbacks: usize = 0,
    readbackFailures: usize = 0,
    readbackPayloadBytes: usize = 0,
    readbackStagingBytes: usize = 0,
    conversions: usize = 0,
    copiedBytes: usize = 0,

    fn add(s: *Stats, comptime field: []const u8, n: usize) void {
        @field(s, field) += n;
        if (!images.claim(n, std.math.maxInt(usize))) unreachable;
    }

    fn subtract(s: *Stats, comptime field: []const u8, n: usize) void {
        @field(s, field) -= n;
        images.refund(n);
    }
};

const readback_limit = 96 * 1024 * 1024;
var cached: Budget = .{};
var images: Budget = .{};
var serial = std.atomic.Value(i64).init(0);
const sync = std.Io.Threaded.global_single_threaded.io();

// Use the same stripe for allocation and release, whichever thread owns
// the last reference. Unrelated planes need no common accounting lock.
// Weak texture entries are keyed by the native handle, pinned until removal.
const Stripe = struct {
    mutex: std.Io.Mutex = .init,
    totals: Stats = .{},
    textures: std.AutoHashMapUnmanaged(Texture.Key, *Block) = .empty,

    fn lock(key: *const anyopaque) *Stripe {
        const addr = @intFromPtr(key);
        const stripe = &stripes[((addr >> 4) ^ (addr >> 12)) % stripes.len];
        stripe.mutex.lockUncancelable(sync);
        return stripe;
    }

    fn unlock(s: *Stripe) void {
        s.mutex.unlock(sync);
    }
};
var stripes: [32]Stripe align(64) = @splat(.{});

pub fn stats() Stats {
    // Only a frame.stats diagnostic snapshot visits all stripes. Writers
    // hold one at most, never across transfers, conversion or backend calls.
    for (&stripes) |*s| s.mutex.lockUncancelable(sync);
    defer for (&stripes) |*s| s.unlock();
    var result = std.mem.zeroes(Stats);
    for (&stripes) |*s| {
        inline for (@typeInfo(Stats).@"struct".field_names) |field| {
            @field(result, field) +|= @field(s.totals, field);
        }
    }
    result.readbackBudgetBytes = readback_limit;
    result.cachedReadbackBytes = cached.bytes();
    result.liveBytes = images.bytes();
    result.peakBytes = images.peakBytes();
    return result;
}

fn size(len: usize) usize {
    return std.mem.alignForward(usize, len, std.heap.pageSize());
}

// The page allocator maps new zero-filled pages. Its raw entry points
// preserve that guarantee and avoid debug poisoning on final UI release.
fn allocate(len: usize) !Plane {
    const n = size(len);
    if (!outputs.claim(n)) return error.OutOfMemory;
    errdefer outputs.refund(n);
    const ptr = pages.rawAlloc(len, .@"16", @returnAddress()) orelse return error.OutOfMemory;
    return @alignCast(ptr[0..len]);
}

fn free(plane: Plane) void {
    if (plane.len == 0) return;
    pages.rawFree(plane, .@"16", @returnAddress());
    outputs.refund(size(plane.len));
}

/// A read holds both the plane and its source. Independent frame numbers,
/// queued conversions and eviction may all outlive one another.
pub const Read = struct {
    block: *Block,
    tile: *Tile,
    rect: Rect,
    bytes: []const u8,

    pub fn release(r: Read) void {
        const b = r.block;
        b.mutex.lockUncancelable(sync);
        b.dropReader(r.tile);
        b.mutex.unlock(sync);
        b.release();
    }
};

const Tile = struct {
    rect: Rect,
    bytes: Plane,
    next: ?*Tile,
    changed: std.Io.Condition = .init,
    ready: bool = false,
    failure: ?anyerror = null,
    readers: usize = 1,
    cached: bool = false,

    fn create(r: Rect, next: ?*Tile) !*Tile {
        const t = try heap.create(Tile);
        errdefer heap.destroy(t);
        t.* = .{ .rect = r, .bytes = try allocate(try r.byteCount()), .next = next };
        const s = Stripe.lock(t);
        s.totals.add("readbackBytes", size(t.bytes.len));
        s.totals.readbacks +|= 1;
        s.unlock();
        return t;
    }

    fn destroy(t: *Tile) void {
        std.debug.assert(t.readers == 0);
        const n = size(t.bytes.len);
        free(t.bytes);
        const s = Stripe.lock(t);
        s.totals.subtract("readbackBytes", n);
        if (t.cached) cached.refund(n);
        s.unlock();
        heap.destroy(t);
    }
};

pub const Block = struct {
    refs: accounting.References = .{},
    memory: Plane = &.{},
    texture: ?Texture = null,
    cost: usize,
    // Buffer leaves are also used for audio and arbitrary binary data.
    // Only mark allocations proven to be image planes.
    id: std.atomic.Value(i64) = .init(0),
    mutex: std.Io.Mutex = .init,
    tiles: ?*Tile = null,
    converted: Plane = &.{},
    viewers: usize = 0,

    pub fn create(len: usize) !*Block {
        const b = try heap.create(Block);
        errdefer heap.destroy(b);
        // Anonymous pages begin zeroed, as required by CT.buffer.
        b.* = .{ .memory = try allocate(len), .cost = size(len) };
        return b;
    }

    pub fn fromTexture(texture: Texture) !*Block {
        // A backend may query pressure while acquiring or releasing a
        // reference. Never call it under a stripe mutex.
        var pin: ?Texture = texture.retain();
        defer if (pin) |held| held.release();
        const s = Stripe.lock(texture.handle);
        defer s.unlock();
        if (s.textures.get(texture.key())) |existing| return existing.retain();
        if (!outputs.claim(texture.cost())) return error.OutOfMemory;
        errdefer outputs.refund(texture.cost());
        const b = try heap.create(Block);
        errdefer heap.destroy(b);
        try s.textures.put(heap, texture.key(), b);
        b.* = .{ .texture = pin, .cost = texture.cost() };
        pin = null;
        b.register(&s.totals, 0);
        return b;
    }

    pub fn mark(b: *Block, copied: usize) void {
        if (b.id.load(.acquire) != 0) return;
        const s = Stripe.lock(b);
        defer s.unlock();
        if (b.id.load(.monotonic) != 0) return;
        b.register(&s.totals, copied);
    }

    fn register(b: *Block, totals: *Stats, copied: usize) void {
        totals.blocks += 1;
        totals.copiedBytes +|= copied;
        if (b.texture != null) totals.add("textureBytes", b.cost) else totals.add("rgbaBytes", b.cost);
        b.id.store(serial.fetchAdd(1, .monotonic) + 1, .release);
    }

    pub fn retain(b: *Block) *Block {
        b.refs.retain();
        return b;
    }

    pub fn release(b: *Block) void {
        if (b.texture) |tex| {
            const s = Stripe.lock(tex.handle);
            defer s.unlock();
            if (!b.refs.drop()) return;
            _ = s.textures.remove(tex.key());
            s.totals.blocks -= 1;
            s.totals.subtract("textureBytes", b.cost);
            if (s.textures.count() == 0) {
                s.textures.deinit(heap);
                s.textures = .empty;
            }
        } else if (!b.refs.drop()) return;
        std.debug.assert(b.viewers == 0);
        free(b.memory);
        while (b.tiles) |t| {
            b.tiles = t.next;
            t.destroy();
        }
        if (b.texture) |t| {
            t.release();
            outputs.refund(b.cost);
        } else if (b.id.load(.acquire) != 0) {
            const s = Stripe.lock(b);
            defer s.unlock();
            s.totals.blocks -= 1;
            s.totals.subtract("rgbaBytes", b.cost);
        }
        heap.destroy(b);
    }

    pub fn read(b: *Block, rect: Rect) !Read {
        const texture = b.texture orelse return error.MissingImageOwner;
        if (!texture.bounds.contains(rect)) return error.InvalidImageRegion;
        return b.readFrom(texture, rect);
    }

    /// Share a completed covering plane or the same in-flight request.
    /// An unrelated rectangle does not queue behind a large GPU transfer.
    fn readFrom(b: *Block, device: anytype, rect: Rect) !Read {
        b.mutex.lockUncancelable(sync);
        defer b.mutex.unlock(sync);
        var it = &b.tiles;
        while (it.*) |tile| : (it = &tile.next) {
            if (tile.failure != null) continue;
            if (tile.ready) {
                if (!tile.rect.contains(rect)) continue;
            } else if (!std.meta.eql(tile.rect, rect)) continue;
            it.* = tile.next;
            tile.next = b.tiles;
            b.tiles = tile;
            tile.readers += 1;
            while (!tile.ready) tile.changed.waitUncancelable(sync, &b.mutex);
            return b.borrow(tile);
        }
        const tile = try Tile.create(rect, b.tiles);
        b.tiles = tile;
        b.mutex.unlock(sync);
        const transfer = device.readback(rect, tile.bytes);
        b.mutex.lockUncancelable(sync);
        tile.ready = true;
        if (transfer) |staged| {
            const s = Stripe.lock(tile);
            s.totals.readbackPayloadBytes +|= tile.bytes.len;
            s.totals.readbackStagingBytes +|= staged;
            s.unlock();
            b.admit(tile);
        } else |err| {
            tile.failure = err;
            const s = Stripe.lock(tile);
            s.totals.readbackFailures +|= 1;
            s.unlock();
        }
        tile.changed.broadcast(sync);
        return b.borrow(tile);
    }

    fn borrow(b: *Block, tile: *Tile) !Read {
        if (tile.failure) |err| {
            b.dropReader(tile);
            return err;
        }
        return .{ .block = b.retain(), .tile = tile, .rect = tile.rect, .bytes = tile.bytes };
    }

    /// Bound lookup and page overhead for many tiny cursor samples. A
    /// larger plane replaces redundant idle crops; live leases never move.
    fn admit(b: *Block, tile: *Tile) void {
        const n = size(tile.bytes.len);
        if (n > readback_limit) return;
        var count: usize = 0;
        var tail: ?*?*Tile = null;
        var it = &b.tiles;
        while (it.*) |t| {
            if (t.cached) {
                if (t.rect.contains(tile.rect)) return;
                if (t.readers == 0) {
                    if (tile.rect.contains(t.rect)) {
                        it.* = t.next;
                        t.destroy();
                        continue;
                    }
                    tail = it;
                }
                count += 1;
            }
            it = &t.next;
        }
        if (count >= 8) {
            const slot = tail orelse return;
            const victim = slot.*.?;
            slot.* = victim.next;
            victim.destroy();
        }
        tile.cached = cached.claim(n, readback_limit);
    }

    fn dropReader(b: *Block, tile: *Tile) void {
        tile.readers -= 1;
        if (tile.readers != 0 or tile.cached) return;
        var it = &b.tiles;
        while (it.*.? != tile) it = &it.*.?.next;
        it.* = tile.next;
        tile.destroy();
    }

    /// A cached projection or a history entry keeps only the original alive.
    /// The display plane is shared while at least one viewer needs it.
    pub fn view(b: *Block, convert: ?Convert) ![]const u8 {
        var cpu: ?Read = null;
        defer if (cpu) |readback| readback.release();
        b.mutex.lockUncancelable(sync);
        defer b.mutex.unlock(sync);
        if (b.viewers == 0 and b.texture != null) {
            // This frontend cannot directly sample the allocation. Share
            // the same full-plane read used by encoders, outside this lock.
            b.mutex.unlock(sync);
            const transfer = b.read(b.texture.?.bounds);
            b.mutex.lockUncancelable(sync);
            cpu = try transfer;
        }
        // Another viewer may have completed conversion during the read.
        if (b.viewers == 0) {
            const source = if (cpu) |r| r.bytes else b.memory;
            const plane = try allocate(source.len);
            const s = Stripe.lock(b);
            s.totals.add("displayBytes", size(plane.len));
            s.totals.conversions +|= 1;
            s.unlock();
            convert.?(plane, source);
            b.converted = plane;
        }
        b.viewers += 1;
        return b.converted;
    }

    pub fn unview(b: *Block) void {
        b.mutex.lockUncancelable(sync);
        defer b.mutex.unlock(sync);
        b.viewers -= 1;
        if (b.viewers != 0) return;
        const bytes = size(b.converted.len);
        free(b.converted);
        b.converted = &.{};
        const s = Stripe.lock(b);
        defer s.unlock();
        s.totals.subtract("displayBytes", bytes);
    }
};

test "over-budget readbacks expire at the final reader, successful smaller reads survive, failure refunds" {
    const Device = struct {
        calls: usize = 0,
        fail: bool = false,
        fn readback(self: *@This(), _: Rect, buf: []u8) !usize {
            self.calls += 1;
            if (self.fail) return error.TestFailure;
            buf[buf.len - 1] = 83;
            return 0;
        }
    };
    const t = std.testing;
    var device = Device{};
    const start = stats();
    const block = try Block.create(4);
    const big: Rect = .{ .width = @intCast(start.readbackBudgetBytes / 4 + 1), .height = 1 };
    const small: Rect = .{ .width = 1, .height = 1 };
    const a = try block.readFrom(&device, big);
    const b = try block.readFrom(&device, big);
    try t.expectEqual(a.bytes.ptr, b.bytes.ptr);
    try t.expectEqual(start.cachedReadbackBytes, stats().cachedReadbackBytes);
    a.release();
    try t.expectEqual(start.readbackBytes + size(b.bytes.len), stats().readbackBytes);
    try t.expectEqual(83, b.bytes[b.bytes.len - 1]);
    b.release();
    try t.expectEqual(start.readbackBytes, stats().readbackBytes);
    try t.expectEqual(1, device.calls);
    device.fail = true;
    try t.expectError(error.TestFailure, block.readFrom(&device, small));
    try t.expectEqual(start.readbackFailures + 1, stats().readbackFailures);
    try t.expectEqual(start.readbackBytes, stats().readbackBytes);
    device.fail = false;
    for (0..3) |_| {
        const read = try block.readFrom(&device, small);
        defer read.release();
        try t.expectEqual(83, read.bytes[3]);
    }
    try t.expectEqual(3, device.calls);
    try t.expectEqual(start.cachedReadbackBytes + size(4), stats().cachedReadbackBytes);
    block.release();
    try t.expectEqual(start.cachedReadbackBytes, stats().cachedReadbackBytes);
    try t.expectEqual(start.liveBytes, stats().liveBytes);
}

test "covered rectangles share their original plane, bounded cache never evicts a live read" {
    const Device = struct {
        calls: usize = 0,
        fn readback(self: *@This(), r: Rect, dst: []u8) !usize {
            self.calls += 1;
            @memset(dst, @truncate(r.x));
            return 256 * @as(usize, r.height);
        }
    };
    const t = std.testing;
    var device = Device{};
    const initial = stats();
    const block = try Block.create(4);
    const area: Rect = .{ .x = 15, .y = 6, .width = 41, .height = 7 };
    const first = try block.readFrom(&device, area);
    {
        const sub = try block.readFrom(&device, .{ .x = 54, .y = 12, .width = 2, .height = 1 });
        defer sub.release();
        try t.expectEqual(first.bytes.ptr, sub.bytes.ptr);
        try t.expectEqual(area, sub.rect);
        try t.expectEqual(1, device.calls);
        try t.expectEqual(initial.readbackPayloadBytes + 41 * 7 * 4, stats().readbackPayloadBytes);
        try t.expectEqual(initial.readbackStagingBytes + 256 * 7, stats().readbackStagingBytes);
    }
    for (0..133) |i| {
        const other = try block.readFrom(&device, .{ .x = @intCast(55 + i), .y = 12, .width = 2, .height = 1 });
        defer other.release();
        try t.expectEqual(55 + i, other.bytes[0]);
        try t.expect(stats().cachedReadbackBytes <= initial.cachedReadbackBytes + 8 * size(8));
    }
    try t.expectEqual(134, device.calls);
    const all = try block.readFrom(&device, .{ .width = 200, .height = 20 });
    all.release();
    try t.expectEqual(initial.cachedReadbackBytes + size(200 * 20 * 4) + size(41 * 7 * 4), stats().cachedReadbackBytes);
    block.release();
    try t.expectEqual(15, first.bytes[0]);
    first.release();
    try t.expectEqual(initial.cachedReadbackBytes, stats().cachedReadbackBytes);
    try t.expectEqual(initial.liveBytes, stats().liveBytes);
}

test "in-flight tiles share success or failure without blocking unrelated transfers" {
    const Device = struct {
        calls: std.atomic.Value(usize) = .init(0),
        open: std.atomic.Value(bool) = .init(false),
        successes: std.atomic.Value(usize) = .init(0),
        failures: std.atomic.Value(usize) = .init(0),
        fail: bool,

        fn readback(self: *@This(), rect: Rect, dst: []u8) !usize {
            _ = self.calls.fetchAdd(1, .monotonic);
            if (rect.x == 9) {
                for (0..1000) |_| {
                    if (self.open.load(.acquire)) break;
                    try std.Io.sleep(std.testing.io, .fromMilliseconds(1), .awake);
                } else return error.Timeout;
                if (self.fail) return error.DeviceLost;
            }
            @memset(dst, @truncate(rect.x));
            return 0;
        }

        fn run(d: *@This(), block: *Block) void {
            const read = block.readFrom(d, .{ .x = 9, .width = 5, .height = 1 }) catch |err| {
                if (err == error.DeviceLost) _ = d.failures.fetchAdd(1, .monotonic);
                return;
            };
            defer read.release();
            if (read.bytes[0] == 9) _ = d.successes.fetchAdd(1, .monotonic);
        }
    };
    const t = std.testing;
    const block = try Block.create(4);
    const start = stats();
    for ([_]bool{ true, false }) |failure| {
        var device = Device{ .fail = failure };
        var threads: [4]std.Thread = undefined;
        var n: usize = 0;
        {
            defer {
                device.open.store(true, .release);
                for (threads[0..n]) |thread| thread.join();
            }
            for (&threads) |*thread| {
                thread.* = try std.Thread.spawn(.{}, Device.run, .{ &device, block });
                n += 1;
            }
            for (0..500) |_| {
                block.mutex.lockUncancelable(sync);
                const joined = if (block.tiles) |tile| tile.readers else 0;
                block.mutex.unlock(sync);
                if (joined == n) break;
                try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
            } else return error.ReadersNotCoalesced;
            const side = try block.readFrom(&device, .{ .x = if (failure) 19 else 20, .width = 1, .height = 1 });
            defer side.release();
            try t.expectEqual(if (failure) @as(u8, 19) else 20, side.bytes[0]);
        }
        try t.expectEqual(2, device.calls.load(.acquire));
        try t.expectEqual(n, if (failure) device.failures.load(.acquire) else device.successes.load(.acquire));
    }
    block.release();
    const end = stats();
    try t.expectEqual(start.readbacks + 4, end.readbacks);
    try t.expectEqual(start.readbackFailures + 1, end.readbackFailures);
    try t.expectEqual(start.readbackPayloadBytes + 28, end.readbackPayloadBytes);
    try t.expectEqual(start.liveBytes, end.liveBytes);
}
