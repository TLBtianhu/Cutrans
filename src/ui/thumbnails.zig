//! Optional inspector decoration. Only a visible item may start a read.
//! A worker owns its path and result and never borrows the panel or package.
const std = @import("std");
const ui = @import("nanoui").ui;
const heap = std.heap.page_allocator;
const S = []const u8;

const Image = struct {
    path: S,
    shown: u64,
    bytes: ?[]u8 = null,
    ready: std.atomic.Value(bool) = .init(false),
    owners: std.atomic.Value(u8) = .init(2),

    fn start(path: S, frame: u64) !*Image {
        const image = try heap.create(Image);
        errdefer heap.destroy(image);
        image.* = .{ .path = try heap.dupe(u8, path), .shown = frame };
        errdefer heap.free(image.path);
        const worker = try std.Thread.spawn(.{ .stack_size = 256 * 1024 }, load, .{image});
        worker.detach();
        return image;
    }

    fn load(self: *Image) void {
        defer self.release();
        var threaded: std.Io.Threaded = .init_single_threaded;
        defer threaded.deinit();
        self.bytes = std.Io.Dir.cwd().readFileAlloc(threaded.io(), self.path, heap, .limited(512 * 1024)) catch null;
        self.ready.store(true, .release);
    }

    fn release(self: *Image) void {
        if (self.owners.fetchSub(1, .acq_rel) != 1) return;
        if (self.bytes) |bytes| heap.free(bytes);
        heap.free(self.path);
        heap.destroy(self);
    }
};

/// At most two outstanding reads and 12 MiB of encoded thumbnails per
/// inspector. The package folder in the key already includes its digest.
pub const Cache = struct {
    entries: [24]?*Image = @splat(null),

    pub fn deinit(self: *Cache) void {
        for (self.entries) |entry| if (entry) |image| image.release();
    }

    pub fn show(self: *Cache, c: *ui.Context, path: S) void {
        var loading: usize = 0;
        var evict: ?usize = null;
        var oldest = c.frame;
        for (self.entries, 0..) |candidate, i| {
            const image = candidate orelse {
                evict = i;
                oldest = 0;
                continue;
            };
            const ready = image.ready.load(.acquire);
            if (std.mem.eql(u8, image.path, path)) {
                image.shown = c.frame;
                if (!ready) {
                    c.changed = true;
                } else if (image.bytes) |bytes| {
                    _ = ui.image(c, .{ .key = path, .source = .{ .encoded = bytes }, .box = .{ .w = 20, .h = 20 }, .radius = 10 });
                }
                return;
            }
            if (!ready) {
                loading += 1;
            } else if (image.shown < oldest) {
                evict = i;
                oldest = image.shown;
            }
        }
        if (loading >= 2) {
            c.changed = true;
            return;
        }
        const index = evict orelse return;
        const next = Image.start(path, c.frame) catch return;
        if (self.entries[index]) |previous| previous.release();
        self.entries[index] = next;
        c.changed = true;
    }
};
