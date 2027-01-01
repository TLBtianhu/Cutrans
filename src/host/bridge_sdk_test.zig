//! Exercise the public C ABI separately from the host-only build.
//! Run via tests/system/accept.py with its packaged SDK examples.
const std = @import("std");
const bridge = @import("execution/bridge.zig");
const testing = std.testing;
const V = std.json.Value;
const CTV = ?*const anyopaque;
extern fn ct_render(*anyopaque, CTV) CTV;
extern fn ct_action(*anyopaque, [*:0]const u8, CTV, CTV) CTV;
extern fn ct_play(*anyopaque, CTV) CTV;
extern fn ct_draw(*anyopaque, CTV, CTV) CTV;
extern fn ct_interact(*anyopaque, CTV, CTV, CTV, CTV) CTV;
extern fn rows_render(*anyopaque, CTV) CTV;
extern fn rows_action(*anyopaque, [*:0]const u8, CTV, CTV) CTV;
extern fn readout_render(*anyopaque, CTV) CTV;

const Fixture = struct {
    a: std.mem.Allocator,
    level: V = .null,
    paths: [16][]const u8 = undefined,
    positions: usize = 0,
    counts: usize = 0,
    n: usize = 0,
    message: ?[]const u8 = null,
    previews: usize = 0,

    fn context(self: *Fixture) bridge.Context {
        return .{ .user = self, .read = read, .trace = trace, .message = &self.message };
    }
    fn read(user: *anyopaque, id: i64, request: V) anyerror!V {
        const self: *Fixture = @ptrCast(@alignCast(user));
        if (id != 23) return error.MissingReference;
        try testing.expectEqualStrings("percent", request.object.get("unit").?.string);
        return bridge.invoke(self.a, self.context(), @ptrCast(&ct_render), "ct_render", self.level, request, null, .null);
    }
    fn trace(user: *anyopaque, path: []const u8, op: bridge.Observation) anyerror!void {
        const self: *Fixture = @ptrCast(@alignCast(user));
        switch (op) {
            .position => self.positions += 1,
            .count => self.counts += 1,
            .field => {
                self.paths[self.n] = try self.a.dupe(u8, path);
                self.n += 1;
            },
            else => {},
        }
    }
    fn json(self: *Fixture, bytes: []const u8) !V {
        return std.json.parseFromSliceLeaky(V, self.a, bytes, .{});
    }
    fn preview(user: *anyopaque) anyerror!V {
        const self: *Fixture = @ptrCast(@alignCast(user));
        self.previews += 1;
        return self.level;
    }
};

test "demo.dial plays the projection, draws a guide and retains only the down span" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    var pool: bridge.Pool = .{};
    defer pool.deinit();
    var f: Fixture = .{ .a = arena.allocator() };
    var ctx = f.context();
    ctx.pool = &pool;
    ctx.editor = "demo.dial/main";
    ctx.view = try f.json(
        \\{"guides":true}
    );
    ctx.preview = Fixture.preview;
    const request = try f.json(
        \\{"unit":"fraction","width":4,"height":1}
    );
    const values = try f.json(
        \\{"amount":0.5}
    );
    f.level = try bridge.invoke(f.a, ctx, @ptrCast(&ct_render), "ct_render", values, request, null, .null);
    const played = try bridge.invoke(f.a, ctx, @ptrCast(&ct_play), "ct_play", f.level, request, null, .null);
    try testing.expectEqual(0, f.previews);
    const drawn = try bridge.invoke(f.a, ctx, @ptrCast(&ct_draw), "ct_draw", values, request, null, .null);
    try testing.expectEqual(1, f.previews);
    const green = [_]u8{ 22, 188, 153, 255 };
    const dark = [_]u8{ 33, 42, 58, 255 };
    const guide = [_]u8{ 255, 216, 99, 255 };
    try testing.expectEqualSlices(u8, &(green ++ green ++ dark ++ dark), pool.data(played).?);
    try testing.expectEqualSlices(u8, &(green ++ green ++ guide ++ dark), pool.data(drawn).?);
    const down = try f.json(
        \\{"phase":"down","x":1,"width":4}
    );
    const started = try bridge.invoke(f.a, ctx, @ptrCast(&ct_interact), "ct_interact", values, request, null, down);
    ctx.gesture = started.object.get("gesture").?;
    try testing.expectEqual(0.25, started.object.get("values").?.object.get("amount").?.float);
    const up = try f.json(
        \\{"phase":"up","x":3,"width":8}
    );
    const finished = try bridge.invoke(f.a, ctx, @ptrCast(&ct_interact), "ct_interact", values, request, null, up);
    try testing.expectEqual(0.75, finished.object.get("values").?.object.get("amount").?.float);
    try testing.expectEqual(0.5, values.object.get("amount").?.float);
}

test "demo.scale, demo.dial and demo.readout exchange normalized requests" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    var f: Fixture = .{ .a = arena.allocator() };
    const request = try f.json(
        \\{"unit":"fraction"}
    );
    const values = try f.json(
        \\{"amount":0.25}
    );
    const args = try f.json(
        \\{"value":0.625}
    );
    const source = try f.json(
        \\{"source":23}
    );
    f.level = try bridge.invoke(f.a, f.context(), @ptrCast(&ct_action), "ct_action", values, request, "set", args);
    try testing.expectEqual(0.25, values.object.get("amount").?.float);
    try testing.expectEqual(0.625, f.level.object.get("amount").?.float);
    const dial = try bridge.invoke(f.a, f.context(), @ptrCast(&ct_render), "ct_render", f.level, request, null, .null);
    try testing.expectEqual(0.625, dial.object.get("reading").?.float);
    const report = try bridge.invoke(f.a, f.context(), @ptrCast(&readout_render), "ct_render", source, request, null, .null);
    try testing.expectEqual(62.5, report.object.get("percent").?.float);
    try testing.expectEqualStrings("fraction", request.object.get("unit").?.string);
    try testing.expectError(error.PluginFailed, bridge.invoke(f.a, f.context(), @ptrCast(&ct_action), "ct_action", values, request, "bad", args));
    try testing.expectEqualStrings("未知动作", f.message.?);
}

test "demo.rows reports stable paths and modifies only the cloned destination" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    var f: Fixture = .{ .a = arena.allocator() };
    const values = try f.json(
        \\{"factor":0.5,"rows":[{"$id":"a","level":0.75},{"$id":"b","level":0.125}]}
    );
    const args = try f.json(
        \\{"source":"a","destination":"b"}
    );
    const request = try f.json("{}");
    const sum = try bridge.invoke(f.a, f.context(), @ptrCast(&rows_render), "ct_render", values, request, null, .null);
    try testing.expectEqual(0.875, sum.object.get("sum").?.float);
    try testing.expectEqual(2, f.positions);
    try testing.expectEqual(1, f.counts);
    try testing.expectEqual(2, f.n);
    try testing.expectEqualStrings("/rows/0/level", f.paths[0]);
    try testing.expectEqualStrings("/rows/1/level", f.paths[1]);
    f.positions = 0;
    f.counts = 0;
    f.n = 0;
    const next = try bridge.invoke(f.a, f.context(), @ptrCast(&rows_action), "ct_action", values, request, "copy", args);
    try testing.expectEqual(0, f.positions);
    try testing.expectEqual(0, f.counts);
    try testing.expectEqual(2, f.n);
    try testing.expectEqualStrings("/rows/@a/level", f.paths[0]);
    try testing.expectEqualStrings("/factor", f.paths[1]);
    try testing.expectEqual(0.125, values.object.get("rows").?.array.items[1].object.get("level").?.float);
    try testing.expectEqual(0.375, next.object.get("rows").?.array.items[1].object.get("level").?.float);
    try testing.expectEqualStrings("b", next.object.get("rows").?.array.items[1].object.get("$id").?.string);
}
