//! One value observation serialized directly into immutable chunks. A reader
//! copies only its requested byte range and never retains the evaluation.
const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const Writer = std.Io.Writer;
const heap = std.heap.c_allocator;
const chunk_size = 16384;
const budget = 96 * 1024 * 1024;

pub const Range = struct {
    offset: usize = 0,
    limit: usize = chunk_size,

    pub fn parse(args: V) !Range {
        const params = j.get(args, "valueRange") orelse return .{};
        if (params != .object) return error.InvalidValueRange;
        for (params.object.keys()) |name| {
            if (!j.eq(name, "offset") and !j.eq(name, "limit")) return error.InvalidValueRange;
        }
        for ([_]S{ "delivery", "targetQuery", "editor", "preview" }) |name| {
            if (j.get(args, name) != null) return error.InvalidValueRange;
        }
        const offset = j.get(params, "offset") orelse j.int(0);
        const limit = j.get(params, "limit") orelse j.int(chunk_size);
        if (offset != .integer or offset.integer < 0 or offset.integer > 9007199254740991 or
            limit != .integer or limit.integer < 4 or limit.integer > 65536) return error.InvalidValueRange;
        return .{ .offset = @intCast(offset.integer), .limit = @intCast(limit.integer) };
    }
};

pub const Document = struct {
    const Chunk = [chunk_size]u8;
    refs: std.atomic.Value(usize) = .init(1),
    chunks: std.ArrayList(*Chunk) = .empty,
    len: usize = 0,

    pub fn render(value: V, cancel: ?*const std.atomic.Value(bool)) !*Document {
        const doc = try heap.create(Document);
        doc.* = .{};
        errdefer doc.release();
        var buf: [4096]u8 = undefined;
        var out = Encoder{
            .writer = .{ .vtable = &.{ .drain = Encoder.drain }, .buffer = &buf },
            .doc = doc,
            .cancel = cancel,
        };
        std.json.Stringify.value(value, .{ .whitespace = .indent_2 }, &out.writer) catch return out.failure;
        try out.append(out.writer.buffered());
        return doc;
    }

    const Encoder = struct {
        writer: Writer,
        doc: *Document,
        cancel: ?*const std.atomic.Value(bool),
        failure: anyerror = error.WriteFailed,

        fn append(self: *Encoder, text: S) !void {
            const doc = self.doc;
            if (text.len > budget - doc.len) return error.ValueTooLarge;
            var rest = text;
            while (rest.len != 0) {
                if (self.cancel) |cancel| if (cancel.load(.acquire)) return error.Cancelled;
                const start = doc.len % chunk_size;
                if (start == 0) {
                    try doc.chunks.ensureUnusedCapacity(heap, 1);
                    doc.chunks.appendAssumeCapacity(try heap.create(Chunk));
                }
                const n = @min(chunk_size - start, rest.len);
                @memcpy(doc.chunks.getLast()[start..][0..n], rest[0..n]);
                doc.len += n;
                rest = rest[n..];
            }
        }

        fn send(self: *Encoder, data: []const S, splat: usize) !usize {
            try self.append(self.writer.buffered());
            self.writer.end = 0;
            const before = self.doc.len;
            for (data[0 .. data.len - 1]) |text| try self.append(text);
            for (0..splat) |_| try self.append(data[data.len - 1]);
            return self.doc.len - before;
        }

        fn drain(w: *Writer, data: []const S, splat: usize) Writer.Error!usize {
            const self: *Encoder = @fieldParentPtr("writer", w);
            return self.send(data, splat) catch |err| {
                self.failure = err;
                return error.WriteFailed;
            };
        }
    };

    pub fn retain(doc: *Document) *Document {
        _ = doc.refs.fetchAdd(1, .monotonic);
        return doc;
    }

    pub fn release(doc: *Document) void {
        if (doc.refs.fetchSub(1, .acq_rel) != 1) return;
        for (doc.chunks.items) |chunk| heap.destroy(chunk);
        doc.chunks.deinit(heap);
        heap.destroy(doc);
    }

    fn boundary(doc: *const Document, index: usize) bool {
        return index == doc.len or doc.chunks.items[index / chunk_size][index % chunk_size] & 0xc0 != 0x80;
    }

    pub fn boundaryBefore(doc: *const Document, index: usize) usize {
        var pos = @min(index, doc.len);
        while (pos > 0 and !doc.boundary(pos)) pos -= 1;
        return pos;
    }

    pub fn read(doc: *const Document, offset: usize, buffer: []u8) !S {
        if (offset > doc.len or !doc.boundary(offset)) return error.InvalidValueRange;
        const end = doc.boundaryBefore(offset + buffer.len);
        var index = offset;
        while (index < end) {
            const chunk = doc.chunks.items[index / chunk_size][index % chunk_size ..];
            const n = @min(chunk.len, end - index);
            @memcpy(buffer[index - offset ..][0..n], chunk[0..n]);
            index += n;
        }
        return buffer[0 .. end - offset];
    }

    fn page(doc: *const Document, a: A, range: Range) !V {
        const buffer = try a.alloc(u8, @min(range.limit, doc.len -| range.offset));
        const text = try doc.read(range.offset, buffer);
        return j.obj(a, .{
            .offset = j.int(@intCast(range.offset)),
            .nextOffset = j.int(@intCast(range.offset + text.len)),
            .totalBytes = j.int(@intCast(doc.len)),
            .text = j.string(text),
        });
    }
};

/// Published and read under the session gate. Rendering and serialization
/// happen before publication, outside the gate. Only the issuing connection
/// can read or release its snapshot.
pub const Store = struct {
    const Entry = struct {
        space: S,
        client: S,
        result: i64,
        revision: i64,
        doc: *Document,
    };
    entries: std.ArrayList(Entry) = .empty,
    charged: usize = 0,
    serial: i64 = 0,

    fn drop(self: *Store, index: usize) void {
        const entry = self.entries.orderedRemove(index);
        self.charged -= entry.doc.chunks.items.len * chunk_size;
        entry.doc.release();
        heap.free(entry.client);
        heap.free(entry.space);
    }

    pub fn purge(self: *Store, space: ?S, client: ?S) void {
        var i = self.entries.items.len;
        while (i > 0) {
            i -= 1;
            const entry = self.entries.items[i];
            if (space) |key| if (!j.eq(entry.space, key)) continue;
            if (client) |key| if (!j.eq(entry.client, key)) continue;
            self.drop(i);
        }
    }

    pub fn deinit(self: *Store) void {
        self.purge(null, null);
        self.entries.deinit(heap);
    }

    pub fn publish(self: *Store, a: A, args: V, result: *V, doc: *Document) !void {
        const revision = try j.number(try j.field(result.*, "revision"));
        if (self.serial >= 9007199254740991) return error.TooManyResults;
        const next = self.serial + 1;
        try result.object.put(a, "valueRange", try doc.page(a, try Range.parse(args)));
        try result.object.put(a, "result", j.int(next));
        const space = try heap.dupe(u8, try j.str(args, "space"));
        errdefer heap.free(space);
        const client = try heap.dupe(u8, try j.optionalString(args, "_client"));
        errdefer heap.free(client);
        try self.entries.ensureUnusedCapacity(heap, 1);
        const charge = doc.chunks.items.len * chunk_size;
        while (self.entries.items.len >= 128 or self.charged + charge > budget) self.drop(0);
        self.entries.appendAssumeCapacity(.{
            .space = space,
            .client = client,
            .result = next,
            .revision = revision,
            .doc = doc.retain(),
        });
        self.charged += charge;
        self.serial = next;
    }

    pub fn call(self: *Store, a: A, op: S, args: V) !V {
        const result = try j.id(try j.field(args, "result"));
        const space = try j.str(args, "space");
        const client = try j.optionalString(args, "_client");
        for (self.entries.items, 0..) |entry, i| {
            if (entry.result != result or !j.eq(space, entry.space) or !j.eq(client, entry.client)) continue;
            if (j.eq(op, "value.release")) {
                const reply = try j.obj(a, .{ .released = V{ .bool = true } });
                self.drop(i);
                return reply;
            }
            return j.obj(a, .{
                .result = j.int(result),
                .revision = j.int(entry.revision),
                .valueRange = try entry.doc.page(a, try Range.parse(args)),
            });
        }
        return error.MissingResult;
    }
};

test "read consecutive UTF-8 ranges of one observation across chunk boundaries" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var phrase: std.ArrayList(u8) = .empty;
    for (0..7200) |_| try phrase.appendSlice(a, "白🦊\n\"蓝");
    const value = try j.obj(a, .{ .phrase = j.string(phrase.items) });
    const doc = try Document.render(value, null);
    defer doc.release();
    const original = try std.json.Stringify.valueAlloc(a, value, .{ .whitespace = .indent_2 });
    try t.expectEqual(original.len, doc.len);
    var offset: usize = 0;
    var buf: [253]u8 = undefined;
    while (offset < original.len) {
        const piece = try doc.read(offset, &buf);
        try t.expect(piece.len > 0 and std.unicode.utf8ValidateSlice(piece));
        try t.expectEqualStrings(original[offset..][0..piece.len], piece);
        offset += piece.len;
    }
    try t.expectError(error.InvalidValueRange, doc.read(std.mem.indexOf(u8, original, "白").? + 1, &buf));
    try t.expectError(error.InvalidValueRange, doc.read(offset + 1, &buf));
    try t.expectEqual(0, (try doc.read(offset, &buf)).len);
}

test "only the owning connection and space retain paged results" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const doc = try Document.render(j.empty, null);
    defer doc.release();
    var store: Store = .{};
    defer store.deinit();
    const args = try j.obj(a, .{ .space = j.string("A"), ._client = j.string("alice"), .result = j.int(1) });
    var result = try j.obj(a, .{ .revision = j.int(17) });
    try store.publish(a, args, &result, doc);
    _ = try store.call(a, "value.read", args);
    for ([_]S{ "_client", "space" }) |key| {
        var wrong = try j.copy(a, args);
        try wrong.object.put(a, key, j.string("other"));
        try t.expectError(error.MissingResult, store.call(a, "value.read", wrong));
        try t.expectError(error.MissingResult, store.call(a, "value.release", wrong));
    }
    for (0..128) |_| try store.publish(a, args, &result, doc);
    try t.expectEqual(128, store.entries.items.len);
    try t.expectError(error.MissingResult, store.call(a, "value.read", args));
    store.purge(null, "alice");
    try t.expectEqual(0, store.charged);
    try store.publish(a, args, &result, doc);
    store.purge("A", null);
    try t.expectEqual(0, store.charged);
}
