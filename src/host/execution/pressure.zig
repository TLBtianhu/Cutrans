//! Pressure coordinates independent owners. It cannot infer ownership from
//! the process footprint and must never free a device or a live reader.
const std = @import("std");
const j = @import("../values.zig");
const platform = @import("../platform/pressure.zig");
const projections = @import("../evaluation/projection_cache.zig");
const instances = @import("instances.zig");
const api = @import("../protocol.zig");
const schema = @import("../validator/schema.zig");
const Level = platform.Level;
pub const Mode = enum { idle, warning, critical };

var system = std.atomic.Value(Level).init(.normal);
var last = std.atomic.Value(Level).init(.normal);
var events = std.atomic.Value(usize).init(0);

pub fn open() void {
    platform.start(onChange);
}

pub fn close() void {
    platform.stop();
}

fn onChange(level: Level) void {
    system.store(level, .release);
    instances.systemCritical(level == .critical);
    projections.systemPressure(switch (level) {
        .normal => null,
        .warning => .warning,
        .critical => .critical,
    });
    if (level == .normal) return;
    _ = events.fetchAdd(1, .monotonic);
    _ = reclaim(if (level == .warning) .warning else .critical);
}

pub fn parse(args: j.V, trim: bool) !Mode {
    if (args != .object) return error.ExpectedObject;
    for (args.object.keys()) |key| {
        if (!j.eq(key, "_client") and !j.eq(key, "instances") and !(trim and j.eq(key, "level"))) return error.UnknownField;
    }
    const value = j.get(args, "level") orelse return .idle;
    const text = j.text(value) catch return error.InvalidPressure;
    if (j.eq(text, "warning")) return .warning;
    if (j.eq(text, "critical")) return .critical;
    return error.InvalidPressure;
}

pub fn page(args: j.V, trim: bool) !?instances.Page {
    const value = j.get(args, "instances") orelse return null;
    if (value == .string and j.eq(value.string, "all")) return .{};
    // Reject a filter on a mutating operation before reclaiming anything.
    if (trim or value != .object) return error.InvalidInstanceQuery;
    var result: instances.Page = .{ .size = api.instance_limit_default };
    var seen: usize = 0;
    inline for (api.instance_query_fields) |field| {
        if (j.get(value, field)) |v| {
            seen += 1;
            if (comptime j.eq(field, "provider")) {
                if (v != .string or !schema.formatName(v.string)) return error.InvalidInstanceQuery;
                result.provider = v.string;
            } else {
                const n = j.number(v) catch return error.InvalidInstanceQuery;
                if (n < @field(api, "instance_" ++ field ++ "_minimum") or
                    n > @field(api, "instance_" ++ field ++ "_maximum")) return error.InvalidInstanceQuery;
                if (comptime j.eq(field, "limit")) {
                    result.size = @intCast(n);
                } else {
                    @field(result, field) = @intCast(n);
                }
            }
        }
    }
    if (seen != value.object.count()) return error.InvalidInstanceQuery;
    return result;
}

pub const Result = struct {
    trimmed: usize = 0,
    shrunk: usize = 0,
    shrunkBytes: usize = 0,
    evictedResults: usize = 0,
    allocatorReleasedBytes: ?usize = null,

    pub fn append(r: Result, a: j.A, reply: *j.V) !void {
        inline for (@typeInfo(Result).@"struct".field_names) |field| {
            const n: ?usize = @field(r, field);
            try reply.object.put(a, field, if (n) |bytes| number(bytes) else .null);
        }
    }
};

// Called from the OS source or a control worker, always outside the session
// gate. Report actual changes in each owner separately. Numeric deltas across
// simultaneous requests do not represent bytes released by this request.
pub fn reclaim(mode: Mode) Result {
    var result = Result{};
    if (mode != .idle) {
        last.store(if (mode == .warning) .warning else .critical, .release);
        result.evictedResults = projections.pressure(if (mode == .warning) .warning else .critical);
    }
    if (mode == .warning) {
        const shrink = instances.shrinkReport();
        result.shrunk = shrink.count;
        result.shrunkBytes = shrink.bytes;
    } else {
        result.trimmed = instances.trim();
        result.allocatorReleasedBytes = platform.relief();
    }
    return result;
}

fn number(n: u64) j.V {
    return j.int(@intCast(@min(n, std.math.maxInt(i64))));
}

pub fn report(a: j.A) !j.V {
    const recent = last.load(.acquire);
    return j.obj(a, .{
        .level = j.string(@tagName(system.load(.acquire))),
        .lastLevel = j.string(if (recent == .normal) "none" else @tagName(recent)),
        .notifications = number(events.load(.acquire)),
        .monitoring = j.V{ .bool = platform.available() },
        .processBytes = if (platform.footprint()) |value| number(value) else j.V.null,
    });
}

test "pressure targets do not silently become destructive trims" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const warning = try j.obj(a, .{ .level = j.string("warning") });
    try std.testing.expectEqual(Mode.idle, try parse(j.empty, true));
    try std.testing.expectEqual(Mode.warning, try parse(warning, true));
    try std.testing.expectError(error.UnknownField, parse(warning, false));
    try std.testing.expectError(error.InvalidPressure, parse(try j.obj(a, .{ .level = j.string("warn") }), true));
    try std.testing.expectError(error.InvalidPressure, parse(try j.obj(a, .{ .level = j.int(1) }), true));
    try std.testing.expectEqual(Mode.critical, try parse(try j.obj(a, .{ .level = j.string("critical") }), true));
}

test "platform events suppress retention until normal, manual trim does not impersonate the OS" {
    const prior = events.load(.monotonic);
    defer onChange(.normal);
    onChange(.warning);
    try std.testing.expect(!projections.predictionsAllowed());
    try std.testing.expectEqual(Level.warning, system.load(.acquire));
    _ = reclaim(.critical);
    try std.testing.expectEqual(Level.warning, system.load(.acquire));
    try std.testing.expectEqual(Level.critical, last.load(.acquire));
    onChange(.critical);
    try std.testing.expectEqual(Level.critical, system.load(.acquire));
    try std.testing.expect(!projections.predictionsAllowed());
    onChange(.normal);
    try std.testing.expectEqual(Level.normal, system.load(.acquire));
    try std.testing.expectEqual(prior + 2, events.load(.monotonic));
}
