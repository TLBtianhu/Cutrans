//! Verify the numeric SDK contract against a real nested host callback.
const std = @import("std");
const b = @import("bridge").Bridge;
const c = @import("api");
const V = std.json.Value;
const empty: V = .{ .object = .empty };
const Task = struct {
    arena: std.mem.Allocator,
    hint: b.Access,
    fn ctx(t: *Task) b.Context {
        return .{ .access = t.hint, .user = t, .read = read };
    }
    fn read(ptr: *anyopaque, id: i64, req: V) anyerror!V {
        const t: *Task = @ptrCast(@alignCast(ptr));
        try std.testing.expectEqual(@as(i64, 7), id);
        try std.testing.expectEqual(@as(usize, 0), req.object.count());
        return b.invoke(t.arena, t.ctx(), @ptrCast(&sample), "ct_render", empty, req, null, .null);
    }
    fn sample(call: *c.CT, _: c.CTV) callconv(.c) c.CTV {
        return call.num.?(call, @floatFromInt(call.accessHint));
    }
    fn forward(call: *c.CT, _: c.CTV) callconv(.c) c.CTV {
        return call.read.?(call, 7, null);
    }
};

test "borrowed hints have public values on render and never enter player state or the request" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    var t: Task = .{ .arena = arena.allocator(), .hint = .single };
    const expected = [_]u32{ c.CT_ACCESS_SINGLE, c.CT_ACCESS_SEQUENCE, c.CT_ACCESS_PREDICTED };
    for ([_]b.Access{ .single, .sequence, .predicted }, expected) |hint, number| {
        t.hint = hint;
        const value = try b.invoke(t.arena, t.ctx(), @ptrCast(&Task.forward), "ct_render", empty, empty, null, .null);
        try std.testing.expectEqual(@as(f64, @floatFromInt(number)), value.float);
        const player = try b.invoke(t.arena, t.ctx(), @ptrCast(&Task.sample), "ct_play", empty, empty, null, .null);
        try std.testing.expectEqual(@as(f64, 0), player.float);
    }
}
