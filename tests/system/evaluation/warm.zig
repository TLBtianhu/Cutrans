//! Every observation may reuse plugin states, from the desktop and over MCP.
//! Edit at random and compare each one with an evaluation that keeps nothing.
const std = @import("std");
const host = @import("session");
const j = host.j;
const V = j.V;

const Bench = struct {
    s: *host.Session,
    space: j.S,
    warm: usize = 0,
    cold: usize = 0,

    fn call(b: *Bench, a: j.A, op: j.S, args: anytype) !V {
        var data = try j.obj(a, args);
        try data.object.put(a, "space", j.string(b.space));
        var detail: ?j.S = null;
        return b.s.call(a, op, data, &detail) catch |err| {
            if (err != error.NoUndo and err != error.NoRedo) std.debug.print("{s} {s} {s}\n", .{ op, @errorName(err), detail orelse "" });
            return err;
        };
    }

    fn value(v: V) !f64 {
        const x = try j.field(try j.field(v, "value"), "value");
        return if (x == .integer) @floatFromInt(x.integer) else x.float;
    }

    fn compare(b: *Bench, a: j.A, id: i64, player: bool) !void {
        var args = try j.obj(a, .{ .space = j.string(b.space), .id = j.int(id) });
        if (player) try args.object.put(a, "player", j.string("warm.sum"));
        var detail: ?j.S = null;
        const kept = b.s.warm;
        b.s.warm = .{};
        const fresh = b.s.call(a, "observe", args, &detail);
        b.s.warm.deinit();
        b.s.warm = kept;
        var raw: host.media.Raw = .{};
        defer raw.deinit();
        const seen = try b.s.raw(a, args, &detail, &raw);
        const x = try value(try fresh);
        if (!player and !(try j.field(try j.field(try fresh, "value"), "cold")).bool) return error.ReferenceWasWarm;
        const again = try value(try b.s.call(a, "observe", args, &detail));
        const y = try value(seen);
        if (x != y or x != again) {
            std.debug.print("composition {d} player {} expected {d} but showed {d}\n", .{ id, player, x, y });
            return error.StaleState;
        }
        if (player) return;
        if ((try j.field(try j.field(seen, "value"), "cold")).bool) b.cold += 1 else b.warm += 1;
    }

    fn draw(b: *Bench, a: j.A, id: i64, fast: bool) !struct { f64, i64 } {
        const args = try j.obj(a, .{
            .space = j.string(b.space),
            .id = j.int(id),
            .editor = j.string("warm.sum/pad"),
            .observer = j.string("test"),
            .viewId = j.string("one"),
            .request = try j.obj(a, .{ .width = j.int(64), .height = j.int(8) }),
        });
        var detail: ?j.S = null;
        var raw: host.media.Raw = .{};
        defer raw.deinit();
        const reply = if (fast) try b.s.raw(a, args, &detail, &raw) else return error.OnlyRaw;
        const shown: f64 = @bitCast(raw.image.?.rgba[0..8].*);
        return .{ shown, (try j.field(reply, "observation")).integer };
    }
};

pub fn main(init: std.process.Init) !void {
    const p = init.arena.allocator();
    var s = try host.Session.init(init.io, p, try host.paths.profile(init), try host.paths.runtime(init));
    defer s.deinit();
    var detail: ?j.S = null;
    var b = Bench{ .s = &s, .space = try j.str(try s.call(p, "blank", j.empty, &detail), "space") };
    var ids: [5]i64 = undefined;
    for (&ids, [_]j.S{ "warm.leaf", "warm.leaf", "warm.sum", "warm.sum", "warm.sum" }, 0..) |*id, plugin, i| {
        var values = try j.obj(p, .{});
        if (i < 2) try values.object.put(p, "n", j.int(@intCast(i + 3))) else {
            try values.object.put(p, "a", j.int(ids[i - 1]));
            try values.object.put(p, "b", j.int(ids[i - 2]));
        }
        id.* = try j.id(try j.field(try b.call(p, "create", .{ .plugin = j.string(plugin), .values = values }), "id"));
    }
    var prng = std.Random.DefaultPrng.init(1231);
    const r = prng.random();
    for (0..1200) |step| {
        var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        defer arena.deinit();
        const a = arena.allocator();
        const leaf = ids[r.uintLessThan(usize, 2)];
        const sum = ids[2 + r.uintLessThan(usize, 3)];
        const n = V{ .float = @floatFromInt(r.intRangeAtMost(i32, -50, 50)) };
        const patch = struct {
            fn make(m: j.A, path: j.S, v: V) !V {
                var list = std.json.Array.init(m);
                try list.append(try j.obj(m, .{ .op = j.string(if (std.mem.endsWith(u8, path, "/-")) "add" else "replace"), .path = j.string(path), .value = v }));
                return .{ .array = list };
            }
        }.make;
        switch (r.uintLessThan(u8, 13)) {
            12 => _ = try b.call(a, "patch", .{ .id = j.int(sum), .patches = try patch(a, "/loose", .{ .bool = r.boolean() }) }),
            0, 1 => _ = try b.call(a, "patch", .{ .id = j.int(leaf), .patches = try patch(a, "/n", n) }),
            2 => _ = try b.call(a, "patch", .{ .id = j.int(leaf), .patches = try patch(a, "/note", j.string(try a.print("{d}", .{step}))) }),
            3 => _ = try b.call(a, "patch", .{ .id = j.int(leaf), .patches = try patch(a, "/rows/-", try j.obj(a, .{ .k = n })) }),
            4, 5 => _ = try b.call(a, "patch", .{ .id = j.int(sum), .patches = try patch(a, "/add", n) }),
            6 => _ = b.call(a, "undo", .{}) catch {},
            7 => _ = b.call(a, "redo", .{}) catch {},
            8 => _ = try b.call(a, "rename", .{ .id = j.int(sum), .title = j.string(try a.print("s{d}", .{step})) }),
            9 => _ = try b.call(a, "patch", .{ .id = j.int(ids[4]), .patches = try patch(a, "/b", j.int(ids[r.uintLessThan(usize, 4)])) }),
            else => {
                // Hold a stroke, look at its preview, then keep or cancel it.
                const plain = try b.draw(a, sum, true);
                const at = @as(f64, @floatFromInt(r.uintLessThan(u32, 60)));
                const press = .{ .observer = j.string("test"), .viewId = j.string("one"), .observation = j.int(plain[1]), .x = V{ .float = at }, .y = j.int(2) };
                var down = try j.obj(a, press);
                try down.object.put(a, "phase", j.string("down"));
                try down.object.put(a, "includeValues", V{ .bool = true });
                try down.object.put(a, "space", j.string(b.space));
                const held = try s.call(a, "pointer", down, &detail);
                const shown = try b.draw(a, sum, true);
                const before = try j.field(try j.field(held, "values"), "add");
                const old = (try j.field(try b.call(a, "read", .{ .id = j.int(sum), .path = j.string("/add") }), "value"));
                const lift = (if (before == .integer) @as(f64, @floatFromInt(before.integer)) else before.float) -
                    (if (old == .integer) @as(f64, @floatFromInt(old.integer)) else old.float);
                if (@abs(shown[0] - plain[0] - lift) > 1e-6) {
                    std.debug.print("step {d} before {d} preview {d} expected change {d}\n", .{ step, plain[0], shown[0], lift });
                    return error.StalePreview;
                }
                // The committed picture stays correct while a preview is open.
                try b.compare(a, sum, false);
                _ = down.object.swapRemove("includeValues");
                try down.object.put(a, "phase", j.string(if (r.boolean()) "up" else "cancel"));
                _ = try s.call(a, "pointer", down, &detail);
            },
        }
        for (0..2) |_| {
            try b.compare(a, ids[r.uintLessThan(usize, 5)], false);
            try b.compare(a, ids[2 + r.uintLessThan(usize, 3)], true);
        }
    }
    if (b.warm < b.cold / 4) return error.NothingWasKept;
    std.debug.print("PASS 1200 random edits, {d} pictures reused a state, {d} started cold, none differed\n", .{ b.warm, b.cold });
}
