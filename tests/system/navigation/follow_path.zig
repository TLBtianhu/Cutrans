//! Run the desktop's read-only traversal with the real session gate and
//! locators, independently of playback timing or a window's frame rate.
const std = @import("std");
const host = @import("session");
const j = host.j;
const expect = std.testing.expect;
const expectError = std.testing.expectError;

fn scalar(v: j.V) f64 {
    return if (v == .integer) @floatFromInt(v.integer) else v.float;
}

fn outcome(value: anyerror!f64) j.V {
    return if (value) |n| .{ .float = n } else |err| j.string(@errorName(err));
}

// The caller owns the session gate until mapPosition has pinned its inputs.
// Run these edits while the slow plugin is resolving the two-step path.
const Edit = struct {
    session: *host.Session,
    op: j.S,
    args: j.V,
    failure: ?anyerror = null,
    done: bool = false,

    fn run(self: *Edit) void {
        const s = self.session;
        s.gate.?.lockUncancelable(s.io);
        defer s.gate.?.unlock(s.io);
        var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        defer arena.deinit();
        var detail: ?j.S = null;
        _ = s.call(arena.allocator(), self.op, self.args, &detail) catch |err| {
            self.failure = err;
            return;
        };
        self.done = true;
    }
};

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    const tests = try std.json.parseFromSliceLeaky(j.V, a, args[2], .{});
    var s = try host.Session.init(init.io, a, try host.paths.profile(init), try host.paths.runtime(init));
    defer s.deinit();
    var detail: ?j.S = null;
    const space = try j.str(try s.call(a, "open", try j.obj(a, .{ .environment = j.string(args[1]) }), &detail), "space");
    var gate: std.Io.Mutex = .init;
    gate.lockUncancelable(init.io);
    defer gate.unlock(init.io);
    s.gate = &gate;
    defer s.gate = null;
    var results = j.empty;
    for (try j.list(tests)) |case| {
        var probes = std.json.Array.init(a);
        const view = try j.str(case, "view");
        const chain = try j.list(try j.field(case, "steps"));
        const root = try j.id(try j.field(chain[0], "id"));
        const leaf = try j.id(try j.field(case, "leaf"));
        const slot: @FieldType(host.Session, "navigation").Key = .{ .space = space, .observer = "test", .view_id = view, .shared = true };
        const scope = try j.obj(a, .{ .space = j.string(space), .observer = j.string(slot.observer), .viewId = j.string(view) });
        var create = try j.copy(a, scope);
        try create.object.put(a, "id", j.int(root));
        _ = try s.call(a, "view.create", create, &detail);
        for (chain) |step| {
            var enter = try j.copy(a, scope);
            for (step.object.keys(), step.object.values()) |k, v| try enter.object.put(a, k, v);
            const result = try s.call(a, "nav.enter", enter, &detail);
            try expect(j.get(result, "ambiguous") == null);
        }
        const nav = &s.navigation;
        const before = try s.call(a, "nav.state", scope, &detail);
        const generation = s.views.get(space, slot.observer, view).?.generation;
        const mark = nav.topFor(slot).route;
        const cursor = try j.str(case, "cursor");
        const connected = (try j.field(case, "connected")).bool;
        try expect(nav.hasPath(slot, root, leaf) == connected and nav.hasPath(slot, leaf, root) == connected);
        try expect(!nav.hasPath(.{ .space = space, .observer = "peer", .view_id = view, .shared = true }, root, leaf));
        for (try j.list(try j.field(case, "probes"))) |probe| {
            const fields = try j.list(probe);
            const result = nav.mapPosition(&s, a, slot, try j.id(fields[0]), try j.id(fields[1]), cursor, scalar(fields[2]));
            try probes.append(outcome(result));
            if (fields[3] == .string) {
                if (result) |_| return error.UnexpectedLocation else |err| try expect(j.eq(@errorName(err), fields[3].string));
            } else try std.testing.expectApproxEqAbs(scalar(fields[3]), try result, 1e-9);
        }
        try expect(host.merge.equal(before, try s.call(a, "nav.state", scope, &detail)));
        try expect(s.views.get(space, slot.observer, view).?.generation == generation);
        try expect(nav.topFor(slot).route == mark);
        if (j.get(case, "retarget")) |patch| {
            _ = try s.call(a, "patch", try j.obj(a, .{
                .space = j.string(space),
                .id = j.int(root),
                .revision = try j.field(before, "revision"),
                .patches = patch,
            }), &detail);
            try expectError(error.StaleReference, nav.mapPosition(&s, a, slot, root, leaf, cursor, 12.25));
            try expectError(error.StaleReference, nav.mapPosition(&s, a, slot, leaf, root, cursor, 1.25));
        }
        if (j.get(case, "during")) |edits| {
            for (try j.list(edits), 0..) |change, i| {
                var edit = Edit{ .session = &s, .op = "nav.clear", .args = scope };
                if (j.get(change, "path")) |path| {
                    var patches = std.json.Array.init(a);
                    try patches.append(try j.obj(a, .{ .op = j.string("replace"), .path = path, .value = try j.field(change, "value") }));
                    edit.op = "patch";
                    edit.args = try j.obj(a, .{
                        .space = j.string(space),
                        .id = j.int(root),
                        .revision = try j.field(s.borrow(space).?.value, "revision"),
                        .patches = j.V{ .array = patches },
                    });
                }
                const peer = try std.Thread.spawn(.{}, Edit.run, .{&edit});
                const result = nav.mapPosition(&s, a, slot, root, leaf, cursor, 1);
                const finished = edit.done;
                gate.unlock(init.io);
                peer.join();
                gate.lockUncancelable(init.io);
                if (edit.failure) |err| return err;
                try expect(finished);
                try probes.append(outcome(result));
                switch (i) {
                    0 => try expect(try result == 1),
                    1 => try expectError(error.StaleInput, result),
                    2 => try expectError(error.StaleNavigation, result),
                    else => unreachable,
                }
            }
        }
        try results.object.put(a, view, try j.obj(a, .{
            .route = j.string(try a.print("{x}", .{mark})),
            .revision = try j.field(before, "revision"),
            .generation = j.int(@intCast(generation)),
            .outcomes = j.V{ .array = probes },
        }));
        std.debug.print("PASS {s} ({d} steps)\n", .{ view, chain.len });
    }
    try std.Io.File.stdout().writeStreamingAll(init.io, try std.json.Stringify.valueAlloc(a, results, .{}));
}
