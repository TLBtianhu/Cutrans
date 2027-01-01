//! Observation policy has no bearing on a composition's projected value.
//! Borrowed keys are kept only while the owning request is alive.
const std = @import("std");
const j = @import("../values.zig");
const equal = @import("../editing/merge.zig").equal;

pub const Mode = enum {
    exact,
    latest,
    continuous,

    /// A continuous observer may hold the last picture, but never present
    /// across a seek, or consume a future prediction ahead of the clock.
    pub fn accepts(self: Mode, wanted: f64, stamp: f64, step: f64) bool {
        if (self != .continuous or step == 0) return wanted == stamp;
        return if (step > 0) stamp <= wanted else stamp >= wanted;
    }
};

pub const Request = struct {
    mode: Mode,
    args: j.V,

    pub fn init(args: j.V, mode: Mode) Request {
        return .{ .args = args, .mode = mode };
    }
    pub fn parse(args: j.V) !Request {
        // Reject malformed metadata requests before replacing an observation.
        _ = try @import("../editing/target_query.zig").Query.parse(args);
        _ = try @import("../delivery/value_pages.zig").Range.parse(args);
        const mode = if (j.get(args, "demand")) |v| j.text(v) catch return error.InvalidDemand else "exact";
        if (j.eq(mode, "exact")) {
            if (j.get(args, "demandTarget") != null) return error.InvalidDemand;
            return init(args, .exact);
        }
        if (!j.eq(mode, "latest")) return error.InvalidDemand;
        for ([_]j.S{ "space", "observer", "viewId" }) |field|
            if ((j.str(args, field) catch return error.InvalidDemand).len == 0) return error.InvalidDemand;
        if (j.get(args, "demandTarget")) |v| {
            const name = j.text(v) catch return error.InvalidDemand;
            if (name.len == 0 or name.len > 128 or !std.unicode.utf8ValidateSlice(name)) return error.InvalidDemand;
        }
        _ = try j.id(try j.field(args, "id"));
        for ([_]j.S{ "editor", "player", "job" }) |key| {
            if (j.get(args, key)) |value| _ = try j.text(value);
        }
        if (j.get(args, "preview")) |value| if (value != .bool) return error.ExpectedBoolean;
        return init(args, .latest);
    }

    fn same(self: Request, other: Request, fields: []const j.S) bool {
        for (fields) |key| {
            const a = j.get(self.args, key);
            const b = j.get(other.args, key);
            if ((a == null) != (b == null)) return false;
            if (a) |value| if (!equal(value, b.?)) return false;
        }
        return true;
    }
    pub fn sameView(self: Request, other: Request) bool {
        return self.same(other, &.{ "space", "observer", "viewId" });
    }
    // An explicitly named slot can follow a switch of composition. When
    // unnamed, infer a position from the source, never from its sampling
    // parameters. Omitted and explicitly defaulted presentation agree.
    fn preview(self: Request) bool {
        return if (j.get(self.args, "preview")) |v| v.bool else false;
    }

    pub fn sameTarget(self: Request, other: Request) bool {
        if (!self.sameView(other)) return false;
        if (j.get(self.args, "demandTarget") != null or j.get(other.args, "demandTarget") != null)
            return self.same(other, &.{"demandTarget"});
        if (!self.same(other, &.{"id"}) or self.preview() != other.preview()) return false;
        for ([_]j.S{ "editor", "player", "job" }) |key|
            if (!j.eq(j.str(self.args, key) catch "", j.str(other.args, key) catch "")) return false;
        return true;
    }

    /// A fairness hint only. Never use this hash to decide replacement.
    pub fn channel(self: Request, owner: u64) u64 {
        var h = std.hash.Wyhash.init(owner);
        h.update(j.str(self.args, "viewId") catch unreachable);
        if (j.str(self.args, "demandTarget")) |key| {
            h.update(key);
        } else |_| {
            const id = j.id(j.get(self.args, "id").?) catch unreachable;
            h.update(std.mem.asBytes(&id));
            h.update(&.{@intFromBool(self.preview())});
            for ([_]j.S{ "editor", "player", "job" }) |key| {
                const name = j.str(self.args, key) catch "";
                h.update(std.mem.asBytes(&name.len));
                h.update(name);
            }
        }
        return h.final();
    }

    pub fn sameSource(self: Request, other: Request) bool {
        return self.sameView(other) and self.same(other, &.{ "id", "editor", "player", "preview", "appearance", "job" });
    }
    pub fn sameSample(self: Request, other: Request) bool {
        return self.sameSource(other) and self.same(other, &.{"request"});
    }
};

test "delivery, client and revision are not sample keys; independent views do not replace each other" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var args = try j.obj(a, .{ .id = j.int(1), .space = j.string("s"), .observer = j.string("o"), .demand = j.string("latest") });
    try std.testing.expectError(error.InvalidDemand, Request.parse(args));
    try args.object.put(a, "viewId", j.string("left"));
    const r = try Request.parse(args);
    var b = try j.copy(a, args);
    try b.object.put(a, "revision", j.int(23));
    try b.object.put(a, "delivery", try j.obj(a, .{ .maxWidth = j.int(128) }));
    try b.object.put(a, "_client", j.string("another"));
    try std.testing.expect(r.sameSample(try Request.parse(b)));
    try b.object.put(a, "request", try j.obj(a, .{ .t = j.int(1) }));
    try std.testing.expect(!r.sameSample(try Request.parse(b)));
    try b.object.put(a, "viewId", j.string("right"));
    try std.testing.expect(!r.sameView(try Request.parse(b)));
    try std.testing.expect(!Mode.latest.accepts(1, 0, 1));
    try std.testing.expect(Mode.continuous.accepts(1, 0, 1));
    try std.testing.expect(!Mode.continuous.accepts(1, 0, -1));
}

test "latest is scoped to a position, separate from the sample and the connection" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const expect = std.testing.expect;
    const original = try j.obj(a, .{ .id = j.int(1), .space = j.string("s"), .observer = j.string("o"), .viewId = j.string("v"), .demand = j.string("latest") });
    const left = try Request.parse(original);
    var args = try j.copy(a, original);
    try args.object.put(a, "preview", .{ .bool = false });
    try args.object.put(a, "request", try j.obj(a, .{ .signal = j.string("other"), .t = j.int(4) }));
    try expect(left.sameTarget(try Request.parse(args)));
    for ([_]j.S{ "space", "observer", "viewId", "editor", "player", "job" }) |field| {
        var different = try j.copy(a, args);
        try different.object.put(a, field, j.string("other"));
        try expect(!left.sameTarget(try Request.parse(different)));
    }
    try args.object.put(a, "preview", .{ .bool = true });
    try expect(!left.sameTarget(try Request.parse(args)));
    try args.object.put(a, "id", j.int(2));
    try args.object.put(a, "demandTarget", j.string("main"));
    const named = try Request.parse(args);
    var change = try j.copy(a, original);
    try change.object.put(a, "demandTarget", j.string("main"));
    const same = try Request.parse(change);
    try expect(!left.sameTarget(same) and named.sameTarget(same));
    try expect(same.channel(42) == named.channel(42));
    try change.object.put(a, "demandTarget", j.string("zoom"));
    try expect(!named.sameTarget(try Request.parse(change)));
    const repeated: [129]u8 = @splat('a');
    for ([_]j.V{ j.int(2), j.string(""), j.string(&repeated), j.V.null }) |bad| {
        try change.object.put(a, "demandTarget", bad);
        try std.testing.expectError(error.InvalidDemand, Request.parse(change));
    }
    try change.object.put(a, "demandTarget", j.string(repeated[0..128]));
    _ = try Request.parse(change);
    try change.object.put(a, "demand", j.string("exact"));
    try std.testing.expectError(error.InvalidDemand, Request.parse(change));
    _ = change.object.orderedRemove("demand");
    try std.testing.expectError(error.InvalidDemand, Request.parse(change));
}
