//! Optional editor metadata belongs to this drawing, never its projection.
const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const V = j.V;
const S = j.S;

pub const Drawing = struct { output: V, targets: ?V = null, plot: ?V = null };

pub fn number(value: V) !f64 {
    return switch (value) {
        .integer => |n| @floatFromInt(n),
        .float => |n| if (std.math.isFinite(n)) n else error.InvalidDrawTarget,
        else => error.InvalidDrawTarget,
    };
}

fn name(value: V) !S {
    if (value != .string or value.string.len == 0 or std.mem.indexOfScalar(u8, value.string, 0) != null)
        return error.InvalidDrawTarget;
    return value.string;
}

fn interval(target: V, start: S, size: S, limit: f64) !void {
    const left = try number(j.get(target, start) orelse .null);
    const right = left + try number(j.get(target, size) orelse .null);
    if (left < 0 or left >= right or right > limit) return error.InvalidDrawTarget;
}

fn validate(a: A, entries: V, request: V, detail: *?S) !void {
    if (entries != .array) return error.InvalidDrawTargets;
    const width = try number(try j.field(request, "width"));
    const height = try number(try j.field(request, "height"));
    var seen: std.StringHashMapUnmanaged(void) = .empty;
    defer seen.deinit(a);
    for (entries.array.items, 0..) |target, i| {
        errdefer detail.* = a.print("targets/{d}", .{i}) catch null;
        if (target != .object) return error.InvalidDrawTarget;
        const key = try name(j.get(target, "key") orelse .null);
        const action = try name(j.get(target, "action") orelse .null);
        try interval(target, "x", "w", width);
        try interval(target, "y", "h", height);
        var count: usize = 6;
        for ([_]S{ "unit", "label" }) |field| if (j.get(target, field)) |v| {
            _ = try name(v);
            count += 1;
        };
        if (j.get(target, "value")) |v| {
            if (v != .string and v != .bool) _ = try number(v);
            count += 1;
        }
        if (target.object.count() != count) return error.InvalidDrawTarget;
        // Neither component can contain NUL. Slashes and other separators
        // remain available to authors for nested object identities.
        const identity = try a.print("{s}\x00{s}", .{ key, action });
        if ((try seen.getOrPut(a, identity)).found_existing) return error.DuplicateDrawTarget;
    }
}

fn checkPlot(plot: V, request: V) !void {
    try interval(plot, "x", "w", try number(try j.field(request, "width")));
    try interval(plot, "y", "h", try number(try j.field(request, "height")));
    const mapping = try j.str(plot, "mapping");
    if (j.eq(mapping, "pick")) {
        if (plot.object.count() != 5) return error.InvalidDrawPlot;
        return;
    }
    if (!j.eq(mapping, "linear") and !j.eq(mapping, "log")) return error.InvalidDrawPlot;
    const left = try number(try j.field(plot, "a"));
    const right = try number(try j.field(plot, "b"));
    if (plot.object.count() != 7 or left == right) return error.InvalidDrawPlot;
    if (j.eq(mapping, "log") and (left <= 0 or right <= 0)) return error.InvalidDrawPlot;
}

pub fn unpack(a: A, value: V, request: V, transport: S, detail: *?S) !Drawing {
    const targets = j.get(value, "targets");
    const plot = j.get(value, "plot");
    if (targets == null and plot == null) {
        if (j.get(value, "output") != null) return error.InvalidDrawTargets;
        return .{ .output = value };
    }
    const output = j.get(value, "output") orelse return error.InvalidDrawTargets;
    const count: usize = if (targets != null and plot != null) 3 else 2;
    if (value.object.count() != count or (j.eq(transport, "av") and j.get(output, "image") == null))
        return error.InvalidDrawTargets;
    if (plot) |region| checkPlot(region, request) catch {
        detail.* = "plot";
        return error.InvalidDrawPlot;
    };
    if (targets) |rows| try validate(a, rows, request, detail);
    return .{ .output = output, .targets = targets, .plot = plot };
}

test "one complete plot per editor image, with or without a target directory" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var detail: ?S = null;
    const request = try j.obj(a, .{ .width = j.int(100), .height = j.int(60) });
    var value = try std.json.parseFromSliceLeaky(V, a,
        \\{"output":1,"plot":{"x":0.5,"y":1,"w":99.5,"h":59,"mapping":"log","a":40,"b":2}}
    , .{});
    const single = try unpack(a, value, request, "image", &detail);
    try t.expect(single.plot != null and single.targets == null);
    const plot = value.object.getPtr("plot").?;
    for ([_]struct { S, V }{
        .{ "w", j.int(100) },             .{ "h", j.int(0) },                .{ "x", j.int(-1) },
        .{ "a", j.int(0) },               .{ "a", j.int(2) },                .{ "b", .{ .float = std.math.inf(f64) } },
        .{ "mapping", j.string("pick") }, .{ "mapping", j.string("other") },
    }) |bad| {
        const old = try j.field(plot.*, bad[0]);
        try plot.object.put(a, bad[0], bad[1]);
        try t.expectError(error.InvalidDrawPlot, unpack(a, value, request, "image", &detail));
        try t.expectEqualStrings("plot", detail.?);
        try plot.object.put(a, bad[0], old);
    }
    try plot.object.put(a, "mapping", j.string("pick"));
    _ = plot.object.orderedRemove("a");
    _ = plot.object.orderedRemove("b");
    try value.object.put(a, "targets", .{ .array = std.json.Array.init(a) });
    const both = try unpack(a, value, request, "image", &detail);
    try t.expect(both.plot != null and both.targets != null);
    try t.expectError(error.InvalidDrawTargets, unpack(a, value, request, "av", &detail));
}

test "draw targets are optional, bounded by the source pixels and unique by key and action" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var detail: ?S = null;
    const request = try j.obj(a, .{ .width = j.int(100), .height = j.int(60) });
    const plain = try j.obj(a, .{ .image = j.int(1), .audio = j.int(2) });
    try t.expect((try unpack(a, plain, request, "av", &detail)).targets == null);
    var drawing = try std.json.parseFromSliceLeaky(V, a,
        \\{"output":{"image":1},"targets":[
        \\{"key":"lead","action":"drag","x":0,"y":0,"w":3.5,"h":60,"value":-6,"unit":"dB"},
        \\{"key":"lead","action":"select","x":3.5,"y":0,"w":96.5,"h":30,"value":false}]}
    , .{});
    const result = try unpack(a, drawing, request, "av", &detail);
    try t.expectEqual(2, result.targets.?.array.items.len);
    const last = &drawing.object.getPtr("targets").?.array.items[1];
    try last.object.put(a, "action", j.string("drag"));
    try t.expectError(error.DuplicateDrawTarget, unpack(a, drawing, request, "av", &detail));
    try t.expectEqualStrings("targets/1", detail.?);
    try last.object.put(a, "key", j.string("next"));
    try last.object.put(a, "w", j.int(97));
    try t.expectError(error.InvalidDrawTarget, unpack(a, drawing, request, "av", &detail));
    try last.object.put(a, "w", j.int(94));
    try last.object.put(a, "value", .{ .float = std.math.nan(f64) });
    try t.expectError(error.InvalidDrawTarget, unpack(a, drawing, request, "av", &detail));
    try last.object.put(a, "value", j.string("ok"));
    try last.object.put(a, "extra", j.empty);
    try t.expectError(error.InvalidDrawTarget, unpack(a, drawing, request, "av", &detail));
}
