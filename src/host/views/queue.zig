//! A view may carry many parked entries. Hold one immutable tree per entry,
//! so queueing a new snapshot does not copy or encode all the parked trees.
const std = @import("std");
const j = @import("../values.zig");
const documents = @import("../documents.zig");
const Arena = std.heap.ArenaAllocator;
const S = j.S;
const V = j.V;
const heap = if (@import("builtin").is_test) std.testing.allocator else std.heap.c_allocator;

pub const Page = struct {
    arena: Arena,
    value: V,
    refs: std.atomic.Value(usize) = .init(1),
    cache_lock: std.atomic.Mutex = .unlocked,
    encoded: ?S = null,
    indent: usize = 0,

    /// Transfer the arena and all storage backing value on success only.
    pub fn init(arena: Arena, value: V) !*Page {
        // The document's depth budget starts at 16. Each entry is two
        // levels below it (document -> entries -> entry).
        try documents.checkDepth(value, 18);
        return adopt(arena, value);
    }

    fn adopt(arena: Arena, value: V) !*Page {
        const page = try heap.create(Page);
        page.* = .{ .arena = arena, .value = value };
        return page;
    }

    pub fn create(value: V) !*Page {
        try documents.checkDepth(value, 18);
        var arena = Arena.init(heap);
        errdefer arena.deinit();
        const owned = try j.clone(arena.allocator(), value);
        return adopt(arena, owned);
    }

    pub fn retain(self: *Page) *Page {
        _ = self.refs.fetchAdd(1, .monotonic);
        return self;
    }

    pub fn release(self: *Page) void {
        if (self.refs.fetchSub(1, .acq_rel) != 1) return;
        if (self.encoded) |bytes| heap.free(bytes);
        self.arena.deinit();
        heap.destroy(self);
    }

    fn write(self: *Page, stream: *std.json.Stringify) !void {
        // Separate queues can share a page. A racing writer can still
        // encode the immutable value independently without waiting.
        if (!self.cache_lock.tryLock()) return stream.write(self.value);
        defer self.cache_lock.unlock();
        if (self.encoded) |bytes| {
            if (self.indent != stream.indent_level) return stream.write(self.value);
            return stream.print("{s}", .{bytes});
        }

        // documentText uses one contiguous allocating writer. Keep the
        // exact indentation at this level, excluding the field separator
        // emitted by write(). The cache is optional even on allocation failure.
        const start = stream.writer.end;
        try stream.write(self.value);
        const bytes = std.mem.trimStart(u8, stream.writer.buffered()[start..], ": \t\n\r");
        self.indent = stream.indent_level;
        self.encoded = heap.dupe(u8, bytes) catch null;
    }
};

/// All inputs are borrowed until enqueueView returns. No in-progress
/// gesture or other session storage is used by the worker.
pub const Snapshot = struct {
    meta: V,
    keys: []const S,
    entries: []const *Page,
    // Full saves share even large binding lists. A filtered export can
    // put its one-off list directly in meta instead.
    bindings: ?*Page = null,
};

pub const Queued = struct {
    arena: Arena,
    snapshot: Snapshot,

    pub fn capture(allocator: j.A, snapshot: Snapshot) !Queued {
        if (snapshot.keys.len != snapshot.entries.len or snapshot.meta != .object or
            snapshot.meta.object.contains("entries") or
            (snapshot.bindings != null and snapshot.meta.object.contains("bindings"))) return error.InvalidViewFile;
        try documents.checkDepth(snapshot.meta, 16);
        var arena = Arena.init(allocator);
        errdefer arena.deinit();
        const a = arena.allocator();
        const meta = try j.clone(a, snapshot.meta);
        const keys = try a.alloc(S, snapshot.keys.len);
        for (snapshot.keys, keys) |key, *out| out.* = try a.dupe(u8, key);
        const entries = try a.dupe(*Page, snapshot.entries);
        for (entries) |page| _ = page.retain();
        return .{ .arena = arena, .snapshot = .{
            .meta = meta,
            .keys = keys,
            .entries = entries,
            .bindings = if (snapshot.bindings) |p| p.retain() else null,
        } };
    }

    pub fn deinit(self: *Queued) void {
        for (self.snapshot.entries) |page| page.release();
        if (self.snapshot.bindings) |p| p.release();
        self.arena.deinit();
    }

    pub fn render(self: *const Queued) !S {
        var seen: std.StringHashMapUnmanaged(void) = .empty;
        defer seen.deinit(heap);
        try seen.ensureTotalCapacity(heap, @intCast(self.snapshot.keys.len));
        for (self.snapshot.keys) |key| {
            if (seen.getOrPutAssumeCapacity(key).found_existing) return error.InvalidViewFile;
        }
        return documents.documentText(heap, self);
    }

    pub fn jsonStringify(self: *const Queued, stream: *std.json.Stringify) !void {
        try stream.beginObject();
        const meta = self.snapshot.meta.object;
        for (meta.keys(), meta.values()) |key, value| {
            try stream.objectField(key);
            try stream.write(value);
        }
        if (self.snapshot.bindings) |p| {
            try stream.objectField("bindings");
            try p.write(stream);
        }
        try stream.objectField("entries");
        try stream.beginObject();
        for (self.snapshot.keys, self.snapshot.entries) |key, page| {
            try stream.objectField(key);
            try page.write(stream);
        }
        try stream.endObject();
        try stream.endObject();
    }
};

test "view files retain no page references on any failed snapshot allocation" {
    const t = std.testing;
    const Check = struct {
        fn capture(a: j.A, snapshot: Snapshot) !void {
            var queued = try Queued.capture(a, snapshot);
            defer queued.deinit();
        }
    };
    var arena = Arena.init(t.allocator);
    defer arena.deinit();
    const meta = try j.obj(arena.allocator(), .{ .active = j.string("live"), .kind = j.string("view") });
    const page = try Page.create(j.empty);
    defer page.release();
    const bindings = try Page.create(.{ .array = std.json.Array.init(t.allocator) });
    defer bindings.release();
    const snapshot = Snapshot{ .meta = meta, .keys = &.{ "live", "parked" }, .entries = &.{ page, page }, .bindings = bindings };
    try t.checkAllAllocationFailures(t.allocator, Check.capture, .{snapshot});
    try t.expectEqual(1, page.refs.load(.acquire));
    try t.expectEqual(1, bindings.refs.load(.acquire));
}
