//! Immutable drawing metadata. Neither the query nor its result is a render input.
//! Keep the full directory once per source. A reader decodes only its page.
const std = @import("std");
const j = @import("../values.zig");
const api = @import("../protocol.zig");
const number = @import("draw_targets.zig").number;
const A = j.A;
const V = j.V;
const S = j.S;

pub const Region = struct {
    left: f64,
    top: f64,
    right: f64,
    bottom: f64,

    pub fn rect(r: @import("../delivery/pixel_block.zig").Rect) Region {
        return .{ .left = @floatFromInt(r.x), .top = @floatFromInt(r.y), .right = @floatFromInt(r.x + r.width), .bottom = @floatFromInt(r.y + r.height) };
    }

    pub fn point(x: u32, y: u32) Region {
        return .{ .left = @floatFromInt(x), .right = @floatFromInt(x), .top = @floatFromInt(y), .bottom = @floatFromInt(y) };
    }

    pub fn full(r: Region, width: u32, height: u32) bool {
        return r.left == 0 and r.top == 0 and r.right == @as(f64, @floatFromInt(width)) and r.bottom == @as(f64, @floatFromInt(height));
    }

    fn bounds(v: V) !Region {
        const x = try number(try j.field(v, "x"));
        const y = try number(try j.field(v, "y"));
        return .{ .left = x, .top = y, .right = x + try number(try j.field(v, "w")), .bottom = y + try number(try j.field(v, "h")) };
    }

    fn matches(r: Region, item: Region) bool {
        if (r.left >= item.right or r.top >= item.bottom) return false;
        if (r.left == r.right) return r.left >= item.left and r.top >= item.top;
        return r.right > item.left and r.bottom > item.top;
    }
};

const Columns = struct {
    const all = (1 << api.target_columns.len) - 1;
    mask: u16 = all,

    fn parse(v: V) !Columns {
        const fields = j.list(v) catch return error.InvalidTargetQuery;
        if (fields.len == 0 or fields.len > api.target_columns.len) return error.InvalidTargetQuery;
        var result = Columns{ .mask = 0 };
        for (fields) |field| {
            const name = j.text(field) catch return error.InvalidTargetQuery;
            for (api.target_columns, 0..) |k, i| {
                if (j.eq(k, name)) {
                    const bit = @as(u16, 1) << @intCast(i);
                    if (result.mask & bit != 0) return error.InvalidTargetQuery;
                    result.mask |= bit;
                    break;
                }
            } else return error.InvalidTargetQuery;
        }
        return result;
    }

    fn has(self: Columns, comptime field: S) bool {
        inline for (api.target_columns, 0..) |k, i| {
            if (comptime j.eq(k, field)) return (self.mask & (1 << i)) != 0;
        }
        @compileError("unknown target column " ++ field);
    }
};

/// A continuation contains a raw row and the corresponding number of
/// matches already returned. Counts are never taken from client metadata.
const Cursor = struct {
    row: usize,
    offset: usize,

    fn checksum(c: Cursor, q: Query, serial: i64, region: Region) u64 {
        var h = std.hash.Wyhash.init(@intCast(serial));
        h.update(std.mem.asBytes(&c));
        h.update(std.mem.asBytes(&region));
        h.update(q.key orelse "");
        h.update("\x00");
        h.update(q.action orelse "");
        return h.final();
    }

    fn encode(c: Cursor, a: A, q: Query, serial: i64, region: Region) !S {
        return a.print("{x}.{x}.{x}", .{ c.row, c.offset, c.checksum(q, serial, region) });
    }

    fn decode(s: S, q: Query, serial: i64, region: Region, len: usize) !Cursor {
        if (s.len > 50) return error.InvalidTargetQuery;
        for (s) |ch| if (ch != '.' and !std.ascii.isHex(ch)) return error.InvalidTargetQuery;
        var parts = std.mem.splitScalar(u8, s, '.');
        const row = std.fmt.parseInt(usize, parts.next().?, 16) catch return error.InvalidTargetQuery;
        const offset = std.fmt.parseInt(usize, parts.next() orelse return error.InvalidTargetQuery, 16) catch return error.InvalidTargetQuery;
        const check = std.fmt.parseInt(u64, parts.next() orelse return error.InvalidTargetQuery, 16) catch return error.InvalidTargetQuery;
        const c = Cursor{ .row = row, .offset = offset };
        if (parts.next() != null or offset == 0 or offset > row or row >= len or c.checksum(q, serial, region) != check)
            return error.InvalidTargetQuery;
        return c;
    }
};

/// At most one small result per immutable source. Keys and actions are
/// compared using the first matching row in the source, never a borrowed
/// slice of the request. A competing reader can simply miss the cache.
pub const Memo = struct {
    const Entry = struct {
        region: Region,
        has_key: bool,
        has_action: bool,
        first: usize,
        count: usize,
        next: ?Cursor,
    };
    busy: std.atomic.Value(bool) = .init(false),
    entry: ?Entry = null,

    fn get(m: *Memo, region: Region, q: Query, directory: anytype) !?Entry {
        if (m.busy.swap(true, .acquire)) return null;
        const opt = m.entry;
        m.busy.store(false, .release);
        const e = opt orelse return null;
        if (!std.meta.eql(e.region, region) or e.has_key != (q.key != null) or e.has_action != (q.action != null)) return null;
        if (q.key) |key| if (!j.eq(key, try directory.key(e.first))) return null;
        if (q.action) |action| if (!j.eq(action, try directory.action(e.first))) return null;
        return e;
    }

    fn set(m: *Memo, e: Entry) void {
        if (m.busy.swap(true, .acquire)) return;
        m.entry = e;
        m.busy.store(false, .release);
    }
};

pub const Query = struct {
    key: ?S = null,
    action: ?S = null,
    offset: usize = api.target_offset_default,
    limit: usize = api.target_limit_default,
    fields: Columns = .{},
    count: bool = api.target_count_default,
    cursor: ?S = null,

    pub fn parse(args: V) !Query {
        return parsePage(args, false);
    }

    pub fn parsePage(args: V, allow_cursor: bool) !Query {
        const arg = j.get(args, "targetQuery") orelse return .{};
        if (arg != .object) return error.InvalidTargetQuery;
        var result: Query = .{};
        var seen: usize = 0;
        inline for (api.target_query_fields) |field| {
            if (j.get(arg, field)) |v| {
                seen += 1;
                if (comptime j.eq(field, "offset") or j.eq(field, "limit")) {
                    const n = j.number(v) catch return error.InvalidTargetQuery;
                    if (n < 0 or n > @field(api, "target_" ++ field ++ "_maximum")) return error.InvalidTargetQuery;
                    @field(result, field) = @intCast(n);
                } else if (comptime j.eq(field, "fields")) {
                    result.fields = try Columns.parse(v);
                } else if (comptime j.eq(field, "count")) {
                    if (v != .bool) return error.InvalidTargetQuery;
                    result.count = v.bool;
                } else {
                    const s = j.text(v) catch return error.InvalidTargetQuery;
                    if (s.len == 0 or std.mem.findScalar(u8, s, 0) != null) return error.InvalidTargetQuery;
                    @field(result, field) = s;
                }
            }
        }
        if (seen != arg.object.count()) return error.InvalidTargetQuery;
        if (result.cursor != null and (!allow_cursor or j.get(arg, "offset") != null or result.limit == 0)) return error.InvalidTargetQuery;
        if (!result.count and result.limit == 0) return error.InvalidTargetQuery;
        return result;
    }

    /// All fields have already been checked against the full canvas.
    /// Crops, by contrast, must match the full original rectangle.
    pub fn page(q: Query, a: A, region: Region, whole: bool, directory: anytype, memo: ?*Memo, out: *V) !void {
        const n = directory.rows.len;
        const serial = j.id(j.get(out.*, "frame") orelse .null) catch 0;
        const start = if (q.cursor) |s| try Cursor.decode(s, q, serial, region, n) else null;
        const offset = if (start) |c| c.offset else q.offset;
        var items = try std.json.Array.initCapacity(a, @min(q.limit, n));
        var next: ?Cursor = null;
        var total: usize = 0;
        if (whole and q.key == null and q.action == null) {
            total = n;
            const end = @min(n, offset + q.limit);
            for (@min(n, offset)..end) |i| items.appendAssumeCapacity(try directory.value(a, i, q.fields));
            if (end < n and q.limit != 0) next = .{ .row = end, .offset = end };
        } else {
            const cached = if (memo) |m| try m.get(region, q, directory) else null;
            const tally = q.count and cached == null;
            var first: ?usize = if (cached) |e| e.first else null;
            var continuation = start;
            if (cached) |e| {
                total = e.count;
                if (e.next) |hint| {
                    if (continuation == null and hint.offset == offset) continuation = hint;
                }
            }
            // An evicted count, or a request switching from count=false to
            // true, requires a fresh tally. Never infer a count from a cursor.
            var i: usize = if (!tally and continuation != null) continuation.?.row else first orelse 0;
            var matched: usize = if (!tally and continuation != null) continuation.?.offset else 0;
            if (tally or (q.limit != 0 and (cached == null or offset < total))) {
                while (i < n) : (i += 1) {
                    if (!whole and !region.matches(try directory.bounds(i))) continue;
                    if (q.key) |key| if (!j.eq(key, try directory.key(i))) continue;
                    if (q.action) |action| if (!j.eq(action, try directory.action(i))) continue;
                    if (first == null) first = i;
                    if (matched >= offset and q.limit != 0) {
                        if (items.items.len < q.limit) {
                            items.appendAssumeCapacity(try directory.value(a, i, q.fields));
                        } else if (next == null) {
                            next = .{ .row = i, .offset = matched };
                            if (!tally) break;
                        }
                    }
                    matched += 1;
                    if (q.key != null and q.action != null) break;
                }
            }
            if (tally) total = matched;
            if (memo != null and first != null and (tally or cached != null)) {
                memo.?.set(.{ .region = region, .has_key = q.key != null, .has_action = q.action != null, .first = first.?, .count = total, .next = next });
            }
        }
        try out.object.put(a, "targets", .{ .array = items });
        if (q.count) try out.object.put(a, "targetCount", j.int(@intCast(total)));
        if (next) |c| {
            try out.object.put(a, "nextTargetOffset", j.int(@intCast(c.offset)));
            if (serial != 0) try out.object.put(a, "nextTargetCursor", j.string(try c.encode(a, q, serial, region)));
        }
    }
};

pub const Drawing = struct {
    rows: []const V,
    fn bounds(d: Drawing, i: usize) !Region {
        return Region.bounds(d.rows[i]);
    }
    fn key(d: Drawing, i: usize) !S {
        return j.str(d.rows[i], "key");
    }
    fn action(d: Drawing, i: usize) !S {
        return j.str(d.rows[i], "action");
    }
    fn value(d: Drawing, a: A, i: usize, fields: Columns) !V {
        if (fields.mask == Columns.all) return d.rows[i];
        var item = j.empty;
        inline for (api.target_columns) |k| {
            if (fields.has(k)) {
                if (j.get(d.rows[i], k)) |v| try item.object.put(a, k, v);
            }
        }
        return item;
    }
};

// Store validated rows in publication order. Offsets address the same
// allocation as the rest of the source metadata and incur the same charge.
pub const Directory = struct {
    // Store one typed copy of a target, including original widths. Computing
    // width again from rounded endpoints would change sub-pixel handles.
    const coords = .{ "x", "y", "w", "h" };
    const Data = union(enum) { none, text, boolean: bool, integer: i64, float: f64 };
    const Row = struct {
        xywh: [4]f64,
        integers: [4]bool,
        data: Data,
        // Offsets into a shared string pool. Empty label/unit means absent
        // per draw_targets.validate. An empty value string is a valid value.
        start: u32,
        act: u32,
        label: u32,
        unit: u32,
        text: u32,
        end: u32,
    };
    rows: []align(1) const Row,
    bytes: S,

    fn bounds(d: Directory, i: usize) !Region {
        const b = d.rows[i].xywh;
        return .{ .left = b[0], .top = b[1], .right = b[0] + b[2], .bottom = b[1] + b[3] };
    }
    fn key(d: Directory, i: usize) !S {
        const r = d.rows[i];
        return d.bytes[r.start..r.act];
    }
    fn action(d: Directory, i: usize) !S {
        const r = d.rows[i];
        return d.bytes[r.act..r.label];
    }
    fn value(d: Directory, a: A, i: usize, fields: Columns) !V {
        const r = d.rows[i];
        var item = j.empty;
        try item.object.ensureTotalCapacity(a, @popCount(fields.mask));
        if (fields.has("key")) item.object.putAssumeCapacity("key", j.string(try a.dupe(u8, try d.key(i))));
        if (fields.has("action")) item.object.putAssumeCapacity("action", j.string(try a.dupe(u8, try d.action(i))));
        inline for (coords, 0..) |field, k| {
            const n = r.xywh[k];
            if (fields.has(field)) item.object.putAssumeCapacity(field, if (r.integers[k]) j.int(@intFromFloat(n)) else .{ .float = n });
        }
        if (fields.has("label") and r.label < r.unit) item.object.putAssumeCapacity("label", j.string(try a.dupe(u8, d.bytes[r.label..r.unit])));
        if (fields.has("unit") and r.unit < r.text) item.object.putAssumeCapacity("unit", j.string(try a.dupe(u8, d.bytes[r.unit..r.text])));
        if (!fields.has("value")) return item;
        const v: V = switch (r.data) {
            .none => return item,
            .text => j.string(try a.dupe(u8, d.bytes[r.text..r.end])),
            .boolean => |b| .{ .bool = b },
            .integer => |n| j.int(n),
            .float => |f| .{ .float = f },
        };
        item.object.putAssumeCapacity("value", v);
        return item;
    }

    fn append(buf: *std.Io.Writer.Allocating, s: S) !u32 {
        buf.writer.writeAll(s) catch return error.OutOfMemory;
        return std.math.cast(u32, buf.written().len) orelse error.OutOfMemory;
    }
    pub fn pack(a: A, targets: V) !Directory {
        const entries = try j.list(targets);
        const rows = try a.alloc(Row, entries.len);
        var buf = std.Io.Writer.Allocating.init(a);
        for (rows, entries) |*row, entry| {
            inline for (coords, 0..) |field, k| {
                const n = try j.field(entry, field);
                row.xywh[k] = try number(n);
                row.integers[k] = n == .integer;
            }
            row.start = @intCast(buf.written().len);
            row.act = try append(&buf, try j.str(entry, "key"));
            row.label = try append(&buf, try j.str(entry, "action"));
            row.unit = try append(&buf, if (j.get(entry, "label")) |v| try j.text(v) else "");
            row.text = try append(&buf, if (j.get(entry, "unit")) |v| try j.text(v) else "");
            row.end = row.text;
            row.data = if (j.get(entry, "value")) |v| switch (v) {
                .string => |s| blk: {
                    row.end = try append(&buf, s);
                    break :blk .text;
                },
                .bool => |b| .{ .boolean = b },
                .integer => |n| .{ .integer = n },
                .float => |f| .{ .float = f },
                else => return error.InvalidDrawTarget,
            } else .none;
        }
        return .{ .rows = rows, .bytes = buf.written() };
    }

    pub fn size(d: Directory) usize {
        return std.mem.sliceAsBytes(d.rows).len + d.bytes.len;
    }

    pub fn copyTo(d: Directory, dest: *[]u8) Directory {
        const raw = std.mem.sliceAsBytes(d.rows);
        const index = dest.*[0..raw.len];
        const data = dest.*[raw.len..][0..d.bytes.len];
        @memcpy(index, raw);
        @memcpy(data, d.bytes);
        dest.* = dest.*[d.size()..];
        return .{ .rows = std.mem.bytesAsSlice(Row, index), .bytes = data };
    }
};

test "a directory round trip preserves optional fields, exact integers and fractional handle widths" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const input = try std.json.parseFromSliceLeaky(V, a,
        \\[
        \\{"key":"a","action":"t","x":0.0,"y":1,"w":3.2,"h":2},
        \\{"key":"a","action":"拖","x":999.85,"y":1,"w":0.0123,"h":2,"value":-9223372036854775808},
        \\{"key":"猫","action":"t","x":0,"y":0,"w":1,"h":1,"label":"声部","value":"a\\b"},
        \\{"key":"b","action":"t","x":0,"y":0,"w":1,"h":1,"unit":"dB","value":-0.375},
        \\{"key":"c","action":"t","x":0,"y":0,"w":1,"h":1,"value":""},
        \\{"key":"d","action":"t","x":0,"y":0,"w":1,"h":1,"value":false}
        \\]
    , .{});
    const packed_rows = try Directory.pack(a, input);
    var dest = (try a.alloc(u8, packed_rows.size() + 1))[1..];
    const dir = packed_rows.copyTo(&dest);
    try t.expectEqual(0, dest.len);
    for (input.array.items, 0..) |row, i| {
        const copy = try dir.value(a, i, .{});
        try t.expectEqual(row.object.count(), copy.object.count());
        for (row.object.keys(), row.object.values()) |name, expected| {
            const actual = try j.field(copy, name);
            try t.expectEqual(std.meta.activeTag(expected), std.meta.activeTag(actual));
            try t.expectEqualDeep(expected, actual);
        }
    }
}

test "target page touches requested rows only, keeps exact totals local and resumes across a cache miss" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const Table = struct {
        rows: [12288]void = undefined,
        inspected: usize = 0,

        fn key(_: *@This(), _: usize) !S {
            return "key";
        }
        fn action(_: *@This(), i: usize) !S {
            return if (i % 2 == 0) "even" else "odd";
        }
        fn bounds(self: *@This(), _: usize) !Region {
            self.inspected += 1;
            return .{ .left = 0, .top = 0, .right = 5, .bottom = 5 };
        }
        fn value(_: *@This(), _: A, i: usize, _: Columns) !V {
            return j.int(@intCast(i));
        }
    };
    var table = Table{};
    var memo = Memo{};
    const full = Region.rect(.{ .x = 0, .y = 0, .width = 20, .height = 20 });
    const point = Region.point(2, 3);
    const base = try j.obj(a, .{ .frame = j.int(2) });
    var out = try j.copy(a, base);
    try (Query{ .offset = 12285 }).page(a, full, true, &table, &memo, &out);
    try t.expectEqual(0, table.inspected);
    try t.expectEqual(12288, try j.number(try j.field(out, "targetCount")));
    try t.expectEqual(3, (try j.list(try j.field(out, "targets"))).len);

    out = try j.copy(a, base);
    var q = Query{ .limit = 3, .action = "odd", .count = false };
    try q.page(a, point, false, &table, &memo, &out);
    try t.expectEqual(8, table.inspected);
    try t.expect(j.get(out, "targetCount") == null);
    q.cursor = try j.str(out, "nextTargetCursor");
    out = try j.copy(a, base);
    q.count = true;
    try q.page(a, point, false, &table, &memo, &out);
    try t.expectEqual(6144, try j.number(try j.field(out, "targetCount")));
    try t.expectEqual(7, try j.number((try j.list(try j.field(out, "targets")))[0]));
    try t.expectEqual(12296, table.inspected);

    q.cursor = try j.str(out, "nextTargetCursor");
    const replay = q;
    out = try j.copy(a, base);
    table.inspected = 0;
    try q.page(a, point, false, &table, &memo, &out);
    try t.expectEqual(7, table.inspected);
    try t.expectEqual(13, try j.number((try j.list(try j.field(out, "targets")))[0]));
    const prior = out;
    try t.expectError(error.InvalidTargetQuery, q.page(a, Region.point(2, 4), false, &table, &memo, &out));
    q.action = "even";
    try t.expectError(error.InvalidTargetQuery, q.page(a, point, false, &table, &memo, &out));
    q.cursor = null;
    out = try j.copy(a, base);
    try q.page(a, point, false, &table, &memo, &out);
    out = try j.copy(a, base);
    try replay.page(a, point, false, &table, &memo, &out);
    try t.expectEqualDeep(try j.field(prior, "targets"), try j.field(out, "targets"));
    try t.expectEqualStrings(try j.str(prior, "nextTargetCursor"), try j.str(out, "nextTargetCursor"));
    try out.object.put(a, "frame", j.int(3));
    try t.expectError(error.InvalidTargetQuery, replay.page(a, point, false, &table, &memo, &out));
}

test "target fields only change delivery, including missing optional columns and exact numbers" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const rows = try std.json.parseFromSliceLeaky(V, a,
        \\[{"key":"a","action":"drag","x":1,"y":0,"w":1,"h":2,"label":"A","value":-9223372036854775808},
        \\ {"key":"b","action":"drag","x":0,"y":0,"w":1,"h":2}]
    , .{});
    const args = try std.json.parseFromSliceLeaky(V, a,
        \\{"targetQuery":{"fields":["label","value"],"action":"drag","count":false}}
    , .{});
    const q = try Query.parse(args);
    const img = Region.rect(.{ .x = 0, .y = 0, .width = 2, .height = 2 });
    const dir = try Directory.pack(a, rows);
    inline for (.{ dir, Drawing{ .rows = try j.list(rows) } }) |source| {
        var out = j.empty;
        try q.page(a, img, true, source, null, &out);
        const items = try j.list(try j.field(out, "targets"));
        try t.expectEqual(2, items.len);
        try t.expectEqual(2, items[0].object.count());
        try t.expectEqualStrings("A", try j.str(items[0], "label"));
        try t.expectEqual(std.math.minInt(i64), try j.number(try j.field(items[0], "value")));
        try t.expectEqual(0, items[1].object.count());
    }
}
