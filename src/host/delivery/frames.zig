//! Each observation owns its immutable metadata independently of the pixels.
//! Derivatives share the observation and change only the delivery transform.
//! Leases can outlive table entries, the editing space and the plugin itself.
const std = @import("std");
const media = @import("media.zig");
const storage = @import("pixel_block.zig");
const target = @import("../editing/target_query.zig");
pub const Directory = target.Directory;
const j = @import("../values.zig");
const Image = media.Image;
const S = j.S;
const A = j.A;
const V = j.V;
const eq = j.eq;
const heap = std.heap.c_allocator;
const pages = std.heap.page_allocator;
const Counter = std.atomic.Value(usize);

const max_int = 9007199254740991;
const max_frames = 128;
const byte_limit = 96 * 1024 * 1024;
const Encoding = enum { png, rgba, none, file };

fn positive(v: V, zero: bool) !u32 {
    const n = try j.number(v);
    if (n < @as(i64, @intFromBool(!zero)) or n > std.math.maxInt(i32)) return error.InvalidDelivery;
    return @intCast(n);
}

const Rect = storage.Rect;

fn sample(p: u32, original: u32, result: u32) u32 {
    // Pixel centres. Use one exact rational map for display and hit testing.
    return @intCast((2 * @as(u64, p) + 1) * original / (2 * @as(u64, result)));
}

const View = struct {
    crop: Rect,
    width: u32,
    height: u32,
    encoding: Encoding,

    /// Only the local raster view is rebased. Saved observations and
    /// frame.point remain in the full original's coordinate system.
    fn relativeTo(view: View, read: Image.Read) View {
        const plane = read.plane orelse return view;
        std.debug.assert(plane.rect.contains(view.crop));
        var local = view;
        local.crop.x -= plane.rect.x;
        local.crop.y -= plane.rect.y;
        return local;
    }

    fn raster(view: View, a: A, src: Image) !Image {
        const r = view.crop;
        const w = view.width;
        const h = view.height;
        const stride = @as(usize, src.width) * 4;
        const size = @as(usize, w) * h * 4;
        const start = r.y * stride + 4 * @as(usize, r.x);
        if (w == src.width and h == r.height) {
            return .{ .width = w, .height = h, .rgba = src.rgba[start..][0..size] };
        }
        const rgba = try a.alloc(u8, size);
        view.paint(src, rgba);
        return .{ .width = w, .height = h, .rgba = rgba };
    }

    fn paint(view: View, src: Image, rgba: []u8) void {
        const r = view.crop;
        const w = view.width;
        const h = view.height;
        const stride = @as(usize, src.width) * 4;
        const start = r.y * stride + 4 * @as(usize, r.x);
        for (0..h) |y| {
            const row = src.rgba[start + stride * sample(@intCast(y), r.height, h) ..];
            const dest = rgba[y * w * 4 ..][0 .. 4 * w];
            if (w == r.width) {
                @memcpy(dest, row[0..dest.len]);
            } else {
                for (0..w) |x| {
                    const sx = sample(@intCast(x), r.width, w);
                    @memcpy(dest[x * 4 ..][0..4], row[sx * 4 ..][0..4]);
                }
            }
        }
    }

    fn describe(view: View, a: A, src: Image, out: *V) !void {
        if (src.block) |block| try out.object.put(a, "sourceId", j.int(block.id.load(.acquire)));
        try out.object.put(a, "backend", j.string(src.backend()));
        try out.object.put(a, "sourceWidth", j.int(src.width));
        try out.object.put(a, "sourceHeight", j.int(src.height));
        const r = view.crop;
        try out.object.put(a, "crop", try j.obj(a, .{ .x = j.int(r.x), .y = j.int(r.y), .width = j.int(r.width), .height = j.int(r.height) }));
        try out.object.put(a, "width", j.int(view.width));
        try out.object.put(a, "height", j.int(view.height));
        try out.object.put(a, "encoding", j.string(@tagName(view.encoding)));
    }
};

const Delivery = struct {
    view: View,
    path: S = "",

    fn parse(args: V, src: Image) !Delivery {
        if (!src.valid()) return error.InvalidImageSize;
        const d = j.get(args, "delivery") orelse j.empty;
        if (d != .object) return error.InvalidDelivery;
        for (d.object.keys()) |k| {
            if (!eq(k, "crop") and !eq(k, "maxWidth") and !eq(k, "encoding") and !eq(k, "path")) return error.InvalidDelivery;
        }
        var crop = Rect{ .width = src.width, .height = src.height };
        if (j.get(d, "crop")) |v| {
            if (v != .object or v.object.count() != 4) return error.InvalidDelivery;
            inline for (.{ "x", "y", "width", "height" }, 0..) |name, i| {
                @field(crop, name) = try positive(try j.field(v, name), i < 2);
            }
            if (crop.x + crop.width > src.width or crop.y + crop.height > src.height) return error.InvalidDelivery;
        }
        const width = if (j.get(d, "maxWidth")) |m| @min(crop.width, try positive(m, false)) else crop.width;
        const height: u32 = @intCast(@max(1, (@as(u64, width) * crop.height + crop.width / 2) / crop.width));
        const encoding: Encoding = if (j.get(d, "encoding")) |e| std.meta.stringToEnum(Encoding, try j.text(e)) orelse return error.InvalidDelivery else .png;
        const path = if (j.get(d, "path")) |p| try j.text(p) else "";
        if (encoding == .file) {
            if (!std.fs.path.isAbsolute(path) or std.mem.findScalar(u8, path, 0) != null) return error.InvalidDelivery;
        } else if (j.get(d, "path") != null) return error.InvalidDelivery;
        return .{ .view = .{ .crop = crop, .width = width, .height = height, .encoding = encoding }, .path = path };
    }

    fn send(d: Delivery, a: A, src: Image, out: *V, codecs: media.Codecs) !void {
        try d.view.describe(a, src, out);
        if (d.view.encoding == .none) return;
        var temp = std.heap.ArenaAllocator.init(pages);
        defer temp.deinit();
        const read = try src.cpuRegion(d.view.crop);
        defer read.release();
        const tile = try d.view.relativeTo(read).raster(temp.allocator(), read.image);
        switch (d.view.encoding) {
            .none => unreachable,
            .png => try out.object.put(a, "image", try codecs.image(a, tile)),
            .rgba => try out.object.put(a, "rgba", try media.base64(a, tile.rgba)),
            .file => {
                try out.object.put(a, "path", j.string(try a.dupe(u8, d.path)));
                try out.object.put(a, "bytes", j.int(@intCast(tile.rgba.len)));
                var threaded: std.Io.Threaded = .init_single_threaded;
                const io = threaded.io();
                var file = try std.Io.Dir.cwd().createFileAtomic(io, d.path, .{ .replace = false });
                defer file.deinit(io);
                try file.file.writeStreamingAll(io, tile.rgba);
                try file.link(io);
            },
        }
    }
};

const Ledger = struct {
    owners: Counter = .init(1),
    borrows: Counter = .init(0),
    bytes: Counter = .init(0),
    peak: usize = 0,
    pixels: usize = 0,
    mutex: std.c.pthread_mutex_t = .{},
    // The table mutex protects admission, while a concurrent encoder can
    // return its final lease after the table and its mutex are gone.
    held: std.AutoHashMapUnmanaged(*media.Block, usize) = .empty,

    fn charge(l: *Ledger, block: *media.Block, meta: usize, limit: usize) !bool {
        _ = std.c.pthread_mutex_lock(&l.mutex);
        defer _ = std.c.pthread_mutex_unlock(&l.mutex);
        const extra = if (l.held.contains(block)) 0 else block.cost;
        const current = l.bytes.load(.monotonic);
        if (current +| extra +| meta > limit) return false;
        const entry = try l.held.getOrPut(heap, block);
        if (!entry.found_existing) entry.value_ptr.* = 0;
        entry.value_ptr.* += 1;
        l.pixels += extra;
        l.bytes.store(current + extra + meta, .monotonic);
        l.peak = @max(l.peak, current + extra + meta);
        _ = l.owners.fetchAdd(1, .monotonic);
        return true;
    }

    fn refund(l: *Ledger, block: *media.Block, meta: usize) void {
        _ = std.c.pthread_mutex_lock(&l.mutex);
        const count = l.held.getPtr(block).?;
        count.* -= 1;
        var refund_bytes = meta;
        if (count.* == 0) {
            l.pixels -= block.cost;
            refund_bytes += block.cost;
            _ = l.held.remove(block);
        }
        _ = l.bytes.fetchSub(refund_bytes, .monotonic);
        _ = std.c.pthread_mutex_unlock(&l.mutex);
        l.release();
    }

    fn release(l: *Ledger) void {
        if (l.owners.fetchSub(1, .acq_rel) == 1) {
            std.debug.assert(l.bytes.load(.monotonic) == 0);
            std.debug.assert(l.borrows.load(.monotonic) == 0 and l.held.count() == 0);
            l.held.deinit(heap);
            _ = std.c.pthread_mutex_destroy(&l.mutex);
            heap.destroy(l);
        }
    }
};

const Source = struct {
    refs: Counter = .init(1),
    ledger: *Ledger,
    epoch: u64,
    watch: u64,
    charge: usize,
    page: []u8,
    image: Image,
    metadata: S,
    directory: ?target.Directory,
    counts: target.Memo = .{},
    observer: S,
    view: S,
    surface: S,
    space: S,
    editor: S,
    player: S,
    appearance: S,
    id: i64,
    revision: i64,

    fn retain(s: *Source) void {
        _ = s.refs.fetchAdd(1, .monotonic);
    }
    fn release(s: *Source) void {
        if (s.refs.fetchSub(1, .acq_rel) != 1) return;
        pages.free(s.page);
        s.ledger.refund(s.image.block.?, s.charge);
        s.image.release();
        heap.destroy(s);
    }
    fn meta(s: *const Source, a: A) !V {
        return std.json.parseFromSliceLeaky(V, a, s.metadata, .{ .allocate = .alloc_always });
    }
};

const Entry = struct {
    serial: i64,
    source: *Source,
    view: View,
    desktop: bool,
};

pub const Lease = struct {
    entry: Entry,
    image: Image,

    pub fn release(l: Lease) void {
        _ = l.entry.source.ledger.borrows.fetchSub(1, .monotonic);
        l.entry.source.release();
    }
    /// Retain the existing pair for a full-size review. Only a different
    /// pixel grid needs its own original. The caller owns the returned pair.
    pub fn presentation(l: Lease, convert: storage.Convert) !Image {
        const view = l.entry.view;
        var img = if (view.width == l.image.width and view.height == l.image.height)
            l.image.retain()
        else blk: {
            const read = try l.image.cpuRegion(view.crop);
            defer read.release();
            const block = try media.Block.create(@as(usize, view.width) * view.height * 4);
            block.mark(0);
            view.relativeTo(read).paint(read.image, block.memory);
            break :blk Image{ .width = view.width, .height = view.height, .rgba = block.memory, .block = block };
        };
        errdefer img.release();
        try img.prepare(convert);
        return img;
    }
};

fn copyTo(dest: *[]u8, src: S) S {
    const result = dest.*[0..src.len];
    @memcpy(result, src);
    dest.* = dest.*[src.len..];
    return result;
}

const Space = struct {
    space: S,
    epoch: u64,
    watch: u64 = 0,
};

pub const Publication = struct {
    watch: u64,
    surface: S = "",
    editor: S = "",
    player: S = "",
    appearance: S = "",
    directory: ?Directory = null,
    plot: ?V = null,
};

pub const Store = struct {
    mutex: std.c.pthread_mutex_t = .{},
    ledger: ?*Ledger = null,
    entries: std.ArrayList(Entry) = .empty,
    spaces: std.ArrayList(Space) = .empty,
    serial: i64 = 0,
    epoch: u64 = 0,
    watch_generation: u64 = 0,
    budget: usize = byte_limit,
    evictions: usize = 0,
    rejected: usize = 0,

    fn lock(self: *Store) void {
        _ = std.c.pthread_mutex_lock(&self.mutex);
    }
    fn unlock(self: *Store) void {
        _ = std.c.pthread_mutex_unlock(&self.mutex);
    }
    pub fn deinit(self: *Store) void {
        for (self.entries.items) |entry| entry.source.release();
        self.entries.deinit(heap);
        for (self.spaces.items) |w| heap.free(w.space);
        self.spaces.deinit(heap);
        if (self.ledger) |l| l.release();
        _ = std.c.pthread_mutex_destroy(&self.mutex);
        self.* = .{};
    }

    fn findSpace(self: *Store, space: S) ?*Space {
        for (self.spaces.items) |*slot| if (eq(slot.space, space)) return slot;
        return null;
    }

    // Called while the caller can still verify that the space is open.
    // Its epoch expires only when that particular space is closed.
    fn ensureSpace(self: *Store, space: S) !*Space {
        if (self.findSpace(space)) |s| return s;
        const name = try heap.dupe(u8, space);
        errdefer heap.free(name);
        self.epoch +%= 1;
        const slot = try self.spaces.addOne(heap);
        slot.* = .{ .space = name, .epoch = self.epoch };
        return slot;
    }

    pub fn mark(self: *Store, space: S) u64 {
        self.lock();
        defer self.unlock();
        return (self.ensureSpace(space) catch return 0).epoch;
    }
    pub fn close(self: *Store, space: S) void {
        self.lock();
        defer self.unlock();
        for (self.spaces.items, 0..) |s, idx| {
            if (eq(s.space, space)) {
                heap.free(self.spaces.swapRemove(idx).space);
                break;
            }
        }
        var i: usize = 0;
        while (i < self.entries.items.len) {
            if (eq(self.entries.items[i].source.space, space)) self.drop(i) else i += 1;
        }
    }
    fn drop(self: *Store, i: usize) void {
        self.entries.orderedRemove(i).source.release();
    }
    pub fn watchMark(self: *Store, space: S) u64 {
        self.lock();
        defer self.unlock();
        return (self.findSpace(space) orelse return 0).watch;
    }
    fn watch(self: *Store, space: S, on: bool) !void {
        self.lock();
        defer self.unlock();
        const slot = try self.ensureSpace(space);
        if (!on) {
            slot.watch = 0;
        } else if (slot.watch == 0) {
            self.watch_generation +%= 1;
            slot.watch = self.watch_generation;
        }
    }
    fn index(self: *Store, space: S, serial: i64) !usize {
        for (self.entries.items, 0..) |e, i| if (e.serial == serial and eq(e.source.space, space)) return i;
        return error.InvalidFrame;
    }
    pub fn borrow(self: *Store, space: S, serial: i64) !Lease {
        self.lock();
        defer self.unlock();
        const e = self.entries.items[try self.index(space, serial)];
        e.source.retain();
        _ = e.source.ledger.borrows.fetchAdd(1, .monotonic);
        return .{ .entry = e, .image = e.source.image };
    }

    // Recheck the same scope and subscription before evicting anything.
    fn claim(self: *Store, space: S, block: *media.Block, n: usize, epoch: u64, generation: u64) !?*Ledger {
        self.lock();
        defer self.unlock();
        const scope = self.findSpace(space) orelse return null;
        if (scope.epoch != epoch or (generation != 0 and generation != scope.watch)) return null;
        if (block.cost +| n > self.budget) {
            self.rejected +|= 1;
            return null;
        }
        if (self.ledger == null) {
            const l = try heap.create(Ledger);
            l.* = .{};
            self.ledger = l;
        }
        const l = self.ledger.?;
        while (!try l.charge(block, n, self.budget)) {
            if (self.entries.items.len == 0) {
                self.rejected +|= 1;
                return null;
            }
            self.evictions +|= 1;
            self.drop(0);
        }
        return l;
    }
    fn remember(self: *Store, epoch: u64, s: *Source, view: View, is_desktop: bool) ?i64 {
        self.lock();
        defer self.unlock();
        const scope = self.findSpace(s.space) orelse return null;
        if (scope.epoch != epoch or self.serial >= max_int) return null;
        if (is_desktop) {
            if (scope.watch == 0 or s.watch != scope.watch) return null;
            for (self.entries.items, 0..) |e, i| {
                // Two mounted images can share the same view and editor
                // while displaying independent pixel grids.
                if (e.desktop and eq(e.source.space, s.space) and eq(e.source.observer, s.observer) and
                    eq(e.source.view, s.view) and eq(e.source.surface, s.surface))
                {
                    self.drop(i);
                    break;
                }
            }
        }
        if (self.entries.items.len >= max_frames) {
            self.evictions +|= 1;
            self.drop(0);
        }
        self.serial += 1;
        self.entries.append(heap, .{ .serial = self.serial, .source = s, .view = view, .desktop = is_desktop }) catch return null;
        s.retain();
        return self.serial;
    }

    fn source(self: *Store, a: A, args: V, out: V, img: Image, epoch: u64, generation: u64, prepared: ?Directory) !?*Source {
        const space = try j.str(args, "space");
        const observer = try j.optionalString(args, "observer");
        const view = try j.optionalString(args, "viewId");
        const id = try j.id(try j.field(out, "id"));
        const revision = try j.number(try j.field(out, "revision"));
        const request = j.get(out, "request") orelse j.empty;
        var info = try j.obj(a, .{ .space = j.string(space), .id = j.int(id), .revision = j.int(revision), .observer = j.string(observer), .viewId = j.string(view), .request = request });
        // Only the result can carry interaction evidence, never the caller.
        for ([_]S{ "observation", "pointer", "format", "preview", "checkedRevision", "surface", "plot" }) |key| {
            if (j.get(out, key)) |v| try info.object.put(a, key, v);
        }
        for ([_]S{ "editor", "player", "appearance" }) |key| {
            if (j.get(out, key) orelse j.get(args, key)) |v| try info.object.put(a, key, v);
        }
        const editor = try j.optionalString(info, "editor");
        const player = try j.optionalString(info, "player");
        const appearance = try j.optionalString(info, "appearance");
        const surface = try j.optionalString(info, "surface");
        const metadata = try std.json.Stringify.valueAlloc(a, info, .{});
        const directory = if (j.get(out, "targets")) |v| try Directory.pack(a, v) else prepared;
        const bytes = space.len + observer.len + view.len + surface.len + editor.len + player.len + appearance.len + metadata.len +
            if (directory) |d| d.size() else 0;
        const charge = std.mem.alignForward(usize, bytes, std.heap.pageSize()) + @sizeOf(Source);
        const l = try self.claim(space, img.block.?, charge, epoch, generation) orelse return null;
        errdefer l.refund(img.block.?, charge);
        const s = try heap.create(Source);
        errdefer heap.destroy(s);
        const page = try pages.alloc(u8, bytes);
        var dest = page;
        s.* = .{
            .ledger = l,
            .epoch = epoch,
            .watch = generation,
            .charge = charge,
            .page = page,
            .space = copyTo(&dest, space),
            .observer = copyTo(&dest, observer),
            .view = copyTo(&dest, view),
            .surface = copyTo(&dest, surface),
            .editor = copyTo(&dest, editor),
            .player = copyTo(&dest, player),
            .appearance = copyTo(&dest, appearance),
            .id = id,
            .revision = revision,
            .image = img.retain(),
            .metadata = copyTo(&dest, metadata),
            .directory = if (directory) |d| d.copyTo(&dest) else null,
        };
        return s;
    }

    /// Only external observations have a delivery request. Retention is
    /// optional even after a successful delivery.
    pub fn capture(self: *Store, a: A, codecs: media.Codecs, args: V, out: *V, img: Image, epoch: u64) !void {
        const query = try target.Query.parse(args);
        const delivery = Delivery.parse(args, img) catch return error.InvalidDelivery;
        try out.object.put(a, "frame", .null);
        try delivery.send(a, img, out, codecs);
        if (try self.record(a, args, out.*, img, delivery.view, 0, epoch, null)) |serial|
            out.object.getPtr("frame").?.* = j.int(serial);
        // Retention is optional. Even if the table refused this frame,
        // the caller must see the same page of the original drawing.
        if (j.get(out.*, "targets")) |v| {
            const region = target.Region.rect(delivery.view.crop);
            const whole = region.full(img.width, img.height);
            // A filtered first page may have computed a reusable total. Keep
            // that result only if the original lease is still available.
            const serial = try j.field(out.*, "frame");
            if (serial == .integer and (!whole or query.key != null or query.action != null)) {
                const space = try j.str(args, "space");
                if (self.borrow(space, serial.integer)) |lease| {
                    defer lease.release();
                    const src = lease.entry.source;
                    return query.page(a, region, whole, src.directory.?, &src.counts, out);
                } else |_| {}
            }
            try query.page(a, region, whole, target.Drawing{ .rows = try j.list(v) }, null, out);
        }
    }

    fn record(self: *Store, a: A, args: V, out: V, img: Image, view: View, generation: u64, epoch: u64, prepared: ?Directory) !?i64 {
        const original = img.owned() catch return null;
        defer original.release();
        const s = self.source(a, args, out, original, epoch, generation, prepared) catch |err| switch (err) {
            error.OutOfMemory => return null,
            else => return err,
        } orelse return null;
        defer s.release();
        return self.remember(epoch, s, view, generation != 0);
    }

    pub fn desktop(self: *Store, a: A, space: S, observer: S, view_id: S, id: i64, revision: i64, request: V, img: Image, info: Publication) !?i64 {
        const epoch = blk: {
            self.lock();
            defer self.unlock();
            const scope = self.findSpace(space) orelse return null;
            if (scope.watch == 0 or scope.watch != info.watch) return null;
            break :blk scope.epoch;
        };
        const args = try j.obj(a, .{ .space = j.string(space), .observer = j.string(observer), .viewId = j.string(view_id) });
        var req = try j.copy(a, request);
        if (!req.object.contains("width")) try req.object.put(a, "width", j.int(img.width));
        if (!req.object.contains("height")) try req.object.put(a, "height", j.int(img.height));
        var out = try j.obj(a, .{ .id = j.int(id), .revision = j.int(revision), .request = req });
        if (info.plot) |plot| try out.object.put(a, "plot", plot);
        inline for (.{ "editor", "player", "appearance", "surface" }) |name| {
            if (@field(info, name).len != 0) try out.object.put(a, name, j.string(@field(info, name)));
        }
        // The desktop already has the original pixels or texture. Never
        // apply the default for an external delivery to an internal lease.
        if (!img.valid()) return error.InvalidImageSize;
        return self.record(a, args, out, img, .{
            .crop = .{ .width = img.width, .height = img.height },
            .width = img.width,
            .height = img.height,
            .encoding = .none,
        }, info.watch, epoch, info.directory);
    }

    fn listing(self: *Store, a: A, space: S) !V {
        var list: [max_frames]Entry = undefined;
        var n: usize = 0;
        {
            self.lock();
            defer self.unlock();
            var i = self.entries.items.len;
            while (i != 0) {
                i -= 1;
                const e = self.entries.items[i];
                if (!eq(space, e.source.space)) continue;
                e.source.retain();
                list[n] = e;
                n += 1;
            }
        }
        defer for (list[0..n]) |e| e.source.release();
        var frames = try std.json.Array.initCapacity(a, n);
        for (list[0..n]) |e| {
            const s = e.source;
            var meta = try j.obj(a, .{ .frame = j.int(e.serial), .id = j.int(s.id), .desktop = V{ .bool = e.desktop }, .observer = j.string(try a.dupe(u8, s.observer)), .viewId = j.string(try a.dupe(u8, s.view)), .revision = j.int(s.revision), .request = try j.field(try s.meta(a), "request") });
            inline for (.{ "editor", "player", "appearance", "surface" }) |name| {
                const value = @field(s, name);
                if (value.len != 0) try meta.object.put(a, name, j.string(try a.dupe(u8, value)));
            }
            try e.view.describe(a, s.image, &meta);
            frames.appendAssumeCapacity(meta);
        }
        return j.obj(a, .{ .frames = V{ .array = frames } });
    }

    fn stats(self: *Store, a: A) !V {
        var current = std.mem.zeroes(struct {
            budgetBytes: usize,
            chargedBytes: usize,
            peakBytes: usize,
            pixelBytes: usize,
            metadataBytes: usize,
            blocks: usize,
            frames: usize,
            borrows: usize,
            evictions: usize,
            rejected: usize,
        });
        {
            self.lock();
            defer self.unlock();
            current.budgetBytes = self.budget;
            current.frames = self.entries.items.len;
            current.evictions = self.evictions;
            current.rejected = self.rejected;
            if (self.ledger) |l| {
                _ = std.c.pthread_mutex_lock(&l.mutex);
                defer _ = std.c.pthread_mutex_unlock(&l.mutex);
                current.chargedBytes = l.bytes.load(.monotonic);
                current.peakBytes = l.peak;
                current.pixelBytes = l.pixels;
                current.metadataBytes = current.chargedBytes - l.pixels;
                current.blocks = l.held.count();
                current.borrows = l.borrows.load(.monotonic);
            }
        }
        const process = storage.stats();
        var info = j.empty;
        inline for (@typeInfo(@TypeOf(process)).@"struct".field_names) |key|
            try info.object.put(a, key, j.int(@intCast(@field(process, key))));
        var result = try j.obj(a, .{ .process = info });
        inline for (@typeInfo(@TypeOf(current)).@"struct".field_names) |key|
            try result.object.put(a, key, j.int(@intCast(@field(current, key))));
        return result;
    }

    fn coordinate(v: V, size: u32) !u32 {
        const f: f64 = switch (v) {
            .integer => |n| @floatFromInt(n),
            .float => |n| n,
            else => return error.OutsideCanvas,
        };
        if (!(f >= 0 and f < @as(f64, @floatFromInt(size)))) return error.OutsideCanvas;
        return @intFromFloat(f);
    }

    pub fn call(self: *Store, a: A, codecs: media.Codecs, op: S, args: V) !V {
        const space = try j.str(args, "space");
        if (eq(op, "frame.watch")) {
            const enabled = try j.field(args, "enabled");
            if (enabled != .bool) return error.ExpectedBoolean;
            try self.watch(space, enabled.bool);
            return j.obj(a, .{ .enabled = enabled });
        }
        if (eq(op, "frame.list")) return self.listing(a, space);
        if (eq(op, "frame.stats")) return self.stats(a);
        if (eq(op, "frame.show")) return error.NoDesktop;
        const serial = try j.id(try j.field(args, "frame"));
        if (eq(op, "frame.release")) {
            self.lock();
            defer self.unlock();
            self.drop(try self.index(space, serial));
            return j.obj(a, .{ .frame = j.int(serial), .released = V{ .bool = true } });
        }
        const query = try target.Query.parsePage(args, eq(op, "frame.point") or eq(op, "frame.targets"));
        const lease = try self.borrow(space, serial);
        defer lease.release();
        const e = lease.entry;
        var out = try e.source.meta(a);
        if (eq(op, "frame.point") or eq(op, "frame.targets")) {
            const v = e.view;
            var region = target.Region.rect(v.crop);
            if (eq(op, "frame.point")) {
                const x = try coordinate(try j.field(args, "x"), v.width);
                const y = try coordinate(try j.field(args, "y"), v.height);
                const sx = v.crop.x + sample(x, v.crop.width, v.width);
                const sy = v.crop.y + sample(y, v.crop.height, v.height);
                region = target.Region.point(sx, sy);
                try out.object.put(a, "x", j.int(sx));
                try out.object.put(a, "y", j.int(sy));
            }
            try out.object.put(a, "frame", j.int(serial));
            if (e.source.directory) |d| {
                try query.page(a, region, region.full(lease.image.width, lease.image.height), d, &e.source.counts, &out);
            } else if (query.cursor != null) return error.InvalidTargetQuery;
            try v.describe(a, lease.image, &out);
            return out;
        }
        if (!eq(op, "frame.get")) return error.UnknownOperation;
        const delivery = Delivery.parse(args, lease.image) catch return error.InvalidDelivery;
        try out.object.put(a, "frame", .null);
        try delivery.send(a, lease.image, &out, codecs);
        if (self.remember(e.source.epoch, e.source, delivery.view, false)) |id| out.object.getPtr("frame").?.* = j.int(id);
        if (e.source.directory) |d| {
            const region = target.Region.rect(delivery.view.crop);
            try query.page(a, region, region.full(lease.image.width, lease.image.height), d, &e.source.counts, &out);
        }
        return out;
    }
};

const tests = std.testing;

fn fake(a: A, text: S) !V {
    return std.json.parseFromSliceLeaky(V, a, text, .{});
}
const fixture = Image{ .width = 4, .height = 3, .rgba = "aaaabbbbccccddddeeeeffffgggghhhhiiiijjjjkkkkllll" };
fn fakeOut(a: A) !V {
    return fake(a,
        \\{"id":7,"revision":11,"request":{"t":1.75,"width":4,"height":3},"observation":851,"pointer":true}
    );
}

test "delivery mapping, sample, token and fresh derivatives from one immutable source" {
    var bank = Store{};
    defer bank.deinit();
    var arena = std.heap.ArenaAllocator.init(tests.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const args = try fake(a,
        \\{"space":"s","observer":"reader","viewId":"stage","delivery":{"crop":{"x":1,"y":0,"width":3,"height":3},"maxWidth":2,"encoding":"rgba"}}
    );
    var out = try fakeOut(a);
    var pix: [fixture.rgba.len]u8 = fixture.rgba[0..fixture.rgba.len].*;
    try bank.capture(a, .{}, args, &out, .{ .width = 4, .height = 3, .rgba = &pix }, bank.mark("s"));
    @memset(&pix, 0);
    try tests.expectEqual(2, (try j.field(out, "width")).integer);
    try tests.expectEqual(2, (try j.field(out, "height")).integer);
    const answer = "bbbbddddjjjjllll";
    var buf: [32]u8 = undefined;
    try tests.expectEqualStrings(std.base64.standard.Encoder.encode(&buf, answer), try j.str(out, "rgba"));
    const lease = try bank.borrow("s", 1);
    defer lease.release();
    const shown = try lease.presentation(testConvert);
    defer shown.release();
    try tests.expectEqualStrings(answer, shown.rgba);
    try tests.expectEqualStrings(fixture.rgba, lease.image.rgba);
    const initial_charge = bank.ledger.?.bytes.load(.monotonic);
    const callargs = try fake(a,
        \\{"space":"s","frame":1,"x":1.5,"y":1}
    );
    const pos = try bank.call(a, .{}, "frame.point", callargs);
    try tests.expectEqual(3, (try j.field(pos, "x")).integer);
    try tests.expectEqual(2, (try j.field(pos, "y")).integer);
    try tests.expectEqual(851, (try j.field(pos, "observation")).integer);
    try tests.expectEqualStrings("reader", try j.str(pos, "observer"));
    try tests.expectEqualStrings("stage", try j.str(pos, "viewId"));
    try tests.expectError(error.InvalidFrame, bank.borrow("other", 1));
    try tests.expectError(error.MissingService, bank.call(a, .{}, "frame.get", callargs));
    const recheck = try fake(a,
        \\{"space":"s","frame":1,"delivery":{"encoding":"rgba"}}
    );
    const full = try bank.call(a, .{}, "frame.get", recheck);
    try tests.expectEqual(2, (try j.field(full, "frame")).integer);
    try tests.expectEqual(4, (try j.field(full, "width")).integer);
    var expected_full: [64]u8 = undefined;
    try tests.expectEqualStrings(std.base64.standard.Encoder.encode(&expected_full, fixture.rgba), try j.str(full, "rgba"));
    try tests.expectEqual(initial_charge, bank.ledger.?.bytes.load(.monotonic));
    _ = try bank.call(a, .{}, "frame.release", callargs);
    try tests.expectError(error.InvalidFrame, bank.borrow("s", 1));
    const child = try bank.borrow("s", 2);
    defer child.release();
    const full_size = try child.presentation(testConvert);
    defer full_size.release();
    try tests.expectEqualStrings(fixture.rgba, full_size.rgba);
}

test "frame budget includes retired readers, delayed capture cannot republish a closed space" {
    var bank = Store{};
    defer bank.deinit();
    var arena = std.heap.ArenaAllocator.init(tests.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const args = try fake(a,
        \\{"space":"s","delivery":{"encoding":"none"}}
    );
    var out = try fakeOut(a);
    const epoch = bank.mark("s");
    try bank.capture(a, .{}, args, &out, fixture, epoch);
    try tests.expect(j.get(out, "image") == null);
    bank.budget = bank.ledger.?.bytes.load(.monotonic);
    {
        const lease = try bank.borrow("s", 1);
        defer lease.release();
        try bank.capture(a, .{}, args, &out, fixture, epoch);
        try tests.expect(j.get(out, "frame").? == .null);
        try tests.expectEqualStrings(fixture.rgba, lease.image.rgba);
        try tests.expectEqual(bank.budget, bank.ledger.?.bytes.load(.monotonic));
    }
    try tests.expectEqual(0, bank.ledger.?.bytes.load(.monotonic));
    try bank.capture(a, .{}, args, &out, fixture, epoch);
    try tests.expectEqual(2, (try j.field(out, "frame")).integer);
    bank.close("s");
    try bank.capture(a, .{}, args, &out, fixture, epoch);
    try tests.expect(j.get(out, "frame").? == .null);
    try tests.expectEqual(0, bank.ledger.?.bytes.load(.monotonic));
    try tests.expectEqual(0, bank.entries.items.len);
}

test "desktop retains an unencoded original; delivery metadata belongs to each derivative" {
    var bank = Store{};
    defer bank.deinit();
    var arena = std.heap.ArenaAllocator.init(tests.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    try bank.watch("s", true);
    const serial = (try bank.desktop(a, "s", "reader", "view", 8, 1, try j.obj(a, .{ .t = V{ .float = 0 } }), fixture, .{ .watch = bank.watchMark("s") })).?;
    const args = try j.obj(a, .{ .space = j.string("s"), .frame = j.int(serial), .x = j.int(3), .y = j.int(2) });
    const point = try bank.call(a, .{}, "frame.point", args);
    try tests.expectEqualStrings("none", try j.str(point, "encoding"));
    try tests.expectEqualStrings("cpu", try j.str(point, "backend"));
    try tests.expectEqual(3, (try j.field(point, "x")).integer);
    try tests.expectEqual(2, (try j.field(point, "y")).integer);
    // No codec was needed for the desktop. An external PNG request still requires one.
    try tests.expectError(error.MissingService, bank.call(a, .{}, "frame.get", args));
    var request = try j.copy(a, args);
    try request.object.put(a, "delivery", try j.obj(a, .{ .encoding = j.string("rgba"), .maxWidth = j.int(2) }));
    const rgba = try bank.call(a, .{}, "frame.get", request);
    try tests.expect(j.get(rgba, "rgba") != null);
    const list = try j.list(try j.field(try bank.call(a, .{}, "frame.list", args), "frames"));
    try tests.expectEqual(2, list.len);
    try tests.expectEqualStrings("rgba", try j.str(list[0], "encoding"));
    try tests.expectEqualStrings("none", try j.str(list[1], "encoding"));
    try tests.expectEqual(2, (try j.field(list[0], "width")).integer);
    try tests.expectEqual(4, (try j.field(list[1], "width")).integer);
    try tests.expectEqual((try j.field(list[0], "sourceId")).integer, (try j.field(list[1], "sourceId")).integer);
}

test "desktop subscriptions replace only that view, borrowed data survives shutdown" {
    var bank = Store{};
    var arena = std.heap.ArenaAllocator.init(tests.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const args = try fake(a,
        \\{"space":"s","enabled":true}
    );
    try tests.expect((try bank.desktop(a, "s", "reader", "view", 8, 1, try j.obj(a, .{ .t = V{ .float = 0 } }), fixture, .{ .watch = 0 })) == null);
    _ = try bank.call(a, .{}, "frame.watch", args);
    try tests.expect(bank.watchMark("s") > 0);
    const generation = bank.watchMark("s");
    _ = try bank.desktop(a, "s", "reader", "view", 8, 1, try j.obj(a, .{ .t = V{ .float = 1 } }), fixture, .{ .watch = generation });
    _ = try bank.desktop(a, "s", "reader", "side", 9, 1, try j.obj(a, .{ .t = V{ .float = 2 } }), fixture, .{ .watch = generation });
    _ = try bank.desktop(a, "s", "reader", "view", 8, 1, try j.obj(a, .{ .t = V{ .float = 3 } }), fixture, .{ .watch = generation });
    const list = try j.list(try j.field(try bank.call(a, .{}, "frame.list", args), "frames"));
    try tests.expectEqual(2, list.len);
    try tests.expectEqual(3, try j.number(try j.field(try j.field(list[0], "request"), "t")));
    try tests.expectError(error.InvalidFrame, bank.borrow("s", 1));
    const retained = try bank.borrow("s", 2);
    defer retained.release();
    bank.close("s");
    try tests.expectEqual(0, bank.watchMark("s"));
    bank.deinit();
    try tests.expectEqualStrings(fixture.rgba, retained.image.rgba);
}

test "file delivery uses exclusive publication and a validated absolute destination" {
    var arena = std.heap.ArenaAllocator.init(tests.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const parent = if (std.c.getenv("CUTRANS_SCRATCH_DIR")) |v| std.mem.span(v) else return error.SkipZigTest;
    var suffix: u64 = undefined;
    tests.io.random(std.mem.asBytes(&suffix));
    const name = try a.print("{s}/frame-{x}.rgba", .{ parent, suffix });
    var bank = Store{};
    defer bank.deinit();
    var out = try fakeOut(a);
    const delivery = try j.obj(a, .{ .encoding = j.string("file"), .path = j.string(name) });
    const args = try j.obj(a, .{ .space = j.string("s"), .delivery = delivery });
    try bank.capture(a, .{}, args, &out, fixture, bank.mark("s"));
    const cwd = std.Io.Dir.cwd();
    defer cwd.deleteFile(tests.io, name) catch {};
    try tests.expectEqual(@as(i64, @intCast(fixture.rgba.len)), (try j.field(out, "bytes")).integer);
    try tests.expectError(error.PathAlreadyExists, bank.capture(a, .{}, args, &out, fixture, bank.mark("s")));
    try tests.expectEqualStrings(fixture.rgba, try cwd.readFileAlloc(tests.io, name, a, .limited(1024)));
}

test "invalid crops, shapes, encodings and points fail before publication" {
    var arena = std.heap.ArenaAllocator.init(tests.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var bank = Store{};
    defer bank.deinit();
    var out = try fakeOut(a);
    for ([_]S{
        \\{"crop":{"x":3,"y":0,"width":2,"height":1}}
        ,
        \\{"crop":{"x":2,"y":-1,"width":2,"height":1}}
        ,
        \\{"crop":{"width":2,"height":1}}
        ,
        \\{"maxWidth":0}
        ,
        \\{"maxWidth":1.5}
        ,
        \\{"encoding":"file","path":"local"}
        ,
        \\{"encoding":"file","path":"/tmp/no\u0000write"}
        ,
        \\{"encoding":"png","path":"/somewhere"}
        ,
        \\{"encoding":"invalid"}
    }) |bad| {
        const args = try j.obj(a, .{ .space = j.string("s"), .delivery = try fake(a, bad) });
        try tests.expectError(error.InvalidDelivery, bank.capture(a, .{}, args, &out, fixture, bank.mark("s")));
        try tests.expectEqual(0, bank.entries.items.len);
    }
    try tests.expectError(error.OutsideCanvas, Store.coordinate(j.int(10), 10));
    try tests.expectError(error.OutsideCanvas, Store.coordinate(.{ .float = -0.5 }, 8));
}

test "tokens cannot be injected and closing a different space preserves publication" {
    var bank = Store{};
    defer bank.deinit();
    var arena = std.heap.ArenaAllocator.init(tests.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const epoch = bank.mark("s");
    _ = bank.mark("t");
    bank.close("t");
    const args = try fake(a,
        \\{"space":"s","frame":1,"x":0,"y":0,"observation":99,"pointer":true,"delivery":{"encoding":"none"}}
    );
    var out = try fake(a,
        \\{"id":1,"revision":1}
    );
    try bank.capture(a, .{}, args, &out, fixture, epoch);
    const point = try bank.call(a, .{}, "frame.point", args);
    try tests.expect(j.get(point, "observation") == null and j.get(point, "pointer") == null);
    bank.close("s");
    _ = bank.mark("s");
    try bank.capture(a, .{}, args, &out, fixture, epoch);
    try tests.expect(j.get(out, "frame").? == .null);
}

test "concurrent reads share one source and retain it after handle eviction" {
    const Worker = struct {
        fn run(store: *Store) void {
            var arena = std.heap.ArenaAllocator.init(pages);
            defer arena.deinit();
            const a = arena.allocator();
            const args = fake(a,
                \\{"space":"s","frame":1,"delivery":{"encoding":"none","maxWidth":2}}
            ) catch unreachable;
            for (0..24) |_| {
                const out = store.call(a, .{}, "frame.get", args) catch unreachable;
                const lease = store.borrow("s", j.get(out, "frame").?.integer) catch unreachable;
                defer lease.release();
                std.debug.assert(eq(lease.image.rgba, fixture.rgba));
            }
        }
    };
    var bank = Store{};
    defer bank.deinit();
    var arena = std.heap.ArenaAllocator.init(tests.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const args = try fake(a,
        \\{"space":"s","frame":1,"delivery":{"encoding":"none"}}
    );
    var out = try fakeOut(a);
    try bank.capture(a, .{}, args, &out, fixture, bank.mark("s"));
    const charge = bank.ledger.?.bytes.load(.monotonic);
    var threads: [4]std.Thread = undefined;
    var n: usize = 0;
    {
        defer for (threads[0..n]) |thread| thread.join();
        for (&threads) |*thread| {
            thread.* = try std.Thread.spawn(.{}, Worker.run, .{&bank});
            n += 1;
        }
    }
    try tests.expectEqual(97, bank.entries.items.len);
    for (97..max_frames + 1) |_| _ = try bank.call(a, .{}, "frame.get", args);
    try tests.expectEqual(max_frames, bank.entries.items.len);
    try tests.expectError(error.InvalidFrame, bank.borrow("s", 1));
    try tests.expectEqual(charge, bank.ledger.?.bytes.load(.monotonic));
}

fn testConvert(dst: []u8, src: S) void {
    for (dst, src) |*d, b| d.* = ~b;
}

test "projection, separate observations and a retired reader share one original and a viewer-only display" {
    const baseline = storage.stats();
    var arena = std.heap.ArenaAllocator.init(tests.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const Pool = @import("../execution/bridge_pool.zig").Pool;
    var producer: Pool = .{};
    defer producer.deinit();
    var receiver: Pool = .{};
    defer receiver.deinit();
    const n = 3840 * 2160 * 4;
    const raw_bytes = try producer.buffer(a, n);
    raw_bytes[n - 1] = 33;
    try tests.expect(try producer.share(&receiver, a, raw_bytes));
    var raw: media.Raw = .{};
    defer raw.deinit();
    const req = try fake(a,
        \\{"width":3840,"height":2160}
    );
    _ = try media.presentRaw(a, &receiver, "image", req, try receiver.putBytes(a, raw_bytes), &raw);
    try raw.detach(a, &receiver);
    producer.deinit();
    receiver.deinit();
    try tests.expectEqual(raw_bytes.ptr, raw.image.?.rgba.ptr);
    const args = try fake(a,
        \\{"space":"s","observer":"a","editor":"test/a","viewId":"v","appearance":"light","delivery":{"encoding":"none"}}
    );
    var bank: Store = .{};
    defer bank.deinit();
    const epoch = bank.mark("s");
    var one = try fakeOut(a);
    try bank.capture(a, .{}, args, &one, raw.image.?, epoch);
    const first_charge = try bank.call(a, .{}, "frame.stats", args);
    const meta = (try j.field(first_charge, "metadataBytes")).integer;
    try tests.expectEqual(n, (try j.field(first_charge, "pixelBytes")).integer);
    // There is room only for a second description, never a second plane.
    bank.budget = n + @as(usize, @intCast(meta)) * 2;
    try bank.watch("s", true);
    const second = (try bank.desktop(a, "s", "b", "main", 8, 21, try j.obj(a, .{ .t = V{ .float = 7.25 } }), raw.image.?, .{
        .watch = bank.watchMark("s"),
        .player = "test.player",
    })).?;
    try tests.expect(second != (try j.field(one, "frame")).integer);
    const entries = try j.list(try j.field(try bank.call(a, .{}, "frame.list", args), "frames"));
    try tests.expectEqual(2, entries.len);
    try tests.expectEqual((try j.field(one, "sourceId")).integer, (try j.field(entries[0], "sourceId")).integer);
    try tests.expectEqualStrings("cpu", try j.str(entries[0], "backend"));
    try tests.expectEqualStrings("test.player", try j.str(entries[0], "player"));
    try tests.expectEqualStrings("test/a", try j.str(entries[1], "editor"));
    try tests.expectEqualStrings("light", try j.str(entries[1], "appearance"));
    var pos = try fake(a,
        \\{"space":"s","frame":2,"x":1,"y":0}
    );
    const desktop = try bank.call(a, .{}, "frame.point", pos);
    try tests.expect(j.get(desktop, "observation") == null and j.get(desktop, "pointer") == null);
    try tests.expectEqual(7.25, (try j.field(try j.field(desktop, "request"), "t")).float);
    try pos.object.put(a, "frame", j.int(1));
    const first = try bank.call(a, .{}, "frame.point", pos);
    try tests.expectEqual(851, (try j.field(first, "observation")).integer);
    try tests.expectEqual(11, (try j.field(first, "revision")).integer);
    {
        const lease = try bank.borrow("s", second);
        defer lease.release();
        try tests.expectEqual(raw_bytes.ptr, lease.image.rgba.ptr);
        try raw.image.?.prepare(testConvert);
        const presentation = try lease.presentation(testConvert);
        defer presentation.release();
        try tests.expectEqual(raw.image.?.display().ptr, presentation.display().ptr);
        raw.deinit();
        bank.close("s");
        const retired = try bank.call(a, .{}, "frame.stats", args);
        try tests.expectEqual(1, (try j.field(retired, "borrows")).integer);
        try tests.expectEqual(0, (try j.field(retired, "frames")).integer);
        try tests.expectEqual(1, (try j.field(retired, "blocks")).integer);
        try tests.expectEqual(n + meta, (try j.field(retired, "chargedBytes")).integer);
        try tests.expectEqual(33, lease.image.rgba[n - 1]);
        try tests.expectEqual(222, presentation.display()[n - 1]);
        const active = storage.stats();
        try tests.expectEqual(baseline.copiedBytes, active.copiedBytes);
        try tests.expectEqual(baseline.rgbaBytes + n, active.rgbaBytes);
        try tests.expectEqual(baseline.displayBytes + n, active.displayBytes);
        try tests.expectEqual(baseline.conversions + 1, active.conversions);
        try tests.expectEqual(baseline.liveBytes + 2 * n, active.liveBytes);
    }
    const ended = try bank.call(a, .{}, "frame.stats", args);
    try tests.expectEqual(0, (try j.field(ended, "borrows")).integer);
    try tests.expectEqual(0, (try j.field(ended, "chargedBytes")).integer);
    try tests.expectEqual(baseline.liveBytes, storage.stats().liveBytes);
}

test "a superseded watch generation cannot evict or replace a newer desktop image" {
    var bank = Store{};
    defer bank.deinit();
    var arena = std.heap.ArenaAllocator.init(tests.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    try bank.watch("s", true);
    const old = Publication{ .watch = bank.watchMark("s") };
    try bank.watch("s", false);
    try bank.watch("s", true);
    const live = Publication{ .watch = bank.watchMark("s") };
    const kept = (try bank.desktop(a, "s", "b", "v", 1, 2, try j.obj(a, .{ .t = V{ .float = 3.5 } }), fixture, live)).?;
    bank.budget = bank.ledger.?.bytes.load(.monotonic);
    try tests.expectEqual(null, try bank.desktop(a, "s", "b", "v", 1, 1, try j.obj(a, .{ .t = V{ .float = 2.5 } }), fixture, old));
    const lease = try bank.borrow("s", kept);
    defer lease.release();
    try tests.expectEqual(3.5, (try j.field(try j.field(try lease.entry.source.meta(a), "request"), "t")).float);
    try tests.expectEqual(0, bank.evictions);
}

test "concurrent viewers prepare once and the original outlives all converted views" {
    const Worker = struct {
        fn prepare(img: *Image) void {
            img.prepare(testConvert) catch unreachable;
        }
    };
    const before = storage.stats();
    const img = try fixture.owned();
    defer img.release();
    var images: [8]Image = undefined;
    var threads: [8]std.Thread = undefined;
    var n: usize = 0;
    {
        defer for (threads[0..n]) |thread| thread.join();
        for (&threads, &images) |*thread, *image| {
            image.* = img.retain();
            thread.* = try std.Thread.spawn(.{}, Worker.prepare, .{image});
            n += 1;
        }
    }
    try tests.expectEqual(before.conversions + 1, storage.stats().conversions);
    const first = images[0].display().ptr;
    for (images) |image| {
        try tests.expectEqual(first, image.display().ptr);
        image.release();
    }
    try tests.expectEqual(before.displayBytes, storage.stats().displayBytes);
    try tests.expectEqual(before.rgbaBytes + std.heap.pageSize(), storage.stats().rgbaBytes);
    try tests.expectEqualStrings(fixture.rgba, img.rgba);
}

test "bounded target pages survive source retirement, and a refused frame still answers" {
    var arena = std.heap.ArenaAllocator.init(tests.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var bank = Store{};
    defer bank.deinit();
    const epoch = bank.mark("s");
    const first = try fake(a,
        \\{"space":"s","delivery":{"encoding":"none"},"targetQuery":{"limit":1}}
    );
    const args = try fake(a,
        \\{"space":"s","frame":1,"targetQuery":{"offset":1}}
    );
    var result: V = undefined;
    {
        var temp = std.heap.ArenaAllocator.init(tests.allocator);
        defer temp.deinit();
        const b = temp.allocator();
        const items = try fake(b,
            \\[{"key":"end","action":"one","x":0,"y":0,"w":0.5,"h":1},{"key":"end","action":"two","label":"声部","x":0.5,"y":0,"w":1,"h":1}]
        );
        const limit = bank.budget;
        bank.budget = 1;
        for (0..2) |i| {
            var original = try fakeOut(b);
            try original.object.put(b, "targets", items);
            try bank.capture(b, .{}, first, &original, fixture, epoch);
            try tests.expectEqual(i == 0, (try j.field(original, "frame")) == .null);
            try tests.expectEqual(2, try j.number(try j.field(original, "targetCount")));
            try tests.expectEqual(1, try j.number(try j.field(original, "nextTargetOffset")));
            bank.budget = limit;
        }
        try tests.expectEqual(1, bank.rejected);
    }
    const bytes = bank.ledger.?.bytes.load(.monotonic);
    result = try bank.call(a, .{}, "frame.targets", args);
    try tests.expectEqual(bytes, bank.ledger.?.bytes.load(.monotonic));
    try tests.expectEqual(1, bank.entries.items.len);
    bank.close("s");
    try tests.expectEqual(0, bank.ledger.?.bytes.load(.monotonic));
    const page = try j.list(try j.field(result, "targets"));
    try tests.expectEqual(1, page.len);
    try tests.expectEqualStrings("声部", try j.str(page[0], "label"));
    try tests.expect(j.get(result, "nextTargetOffset") == null);
}
