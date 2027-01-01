const std = @import("std");
const routing = @import("routing");
const Route = routing.Route;
const limit = 256;

export fn ct_route_valid(route: ?*const Route, count: i32) i32 {
    const r = route orelse return 0;
    if (count < 0 or count > limit or r.target < -1 or r.target > count or
        r.ns < 0 or r.ns > limit or (r.ns != 0 and r.send == null)) return 0;
    for (r.sends()) |s| {
        if (s.dest < 0 or s.dest > count or (s.pre != 0 and s.pre != 1) or !std.math.isFinite(s.scale)) return 0;
    }
    return 1;
}

// Multiple sends to a destination are only one edge for sorting. Keep
// every individual send for forward mixing and the reverse weights pass.
const Edges = struct {
    targets: [limit + 1]std.StaticBitSet(limit + 1) = @splat(.empty),
    incoming: [limit + 1]u32 = @splat(0),

    fn connect(g: *Edges, from: usize, dest: i32) void {
        if (from == 0 or dest <= 0) return;
        const to: usize = @intCast(dest);
        if (g.targets[from].isSet(to)) return;
        g.targets[from].set(to);
        g.incoming[to] += 1;
    }
};

export fn ct_route_order(groups: ?[*]const Route, sidechain: ?[*]const i32, count: i32, output: ?[*]i32) i32 {
    if (count == 0) return 1;
    if (count < 0 or count > limit) return 0;
    const routes = groups orelse return 0;
    const side = sidechain orelse return 0;
    const order = output orelse return 0;
    const n: usize = @intCast(count);
    var graph: Edges = .{};
    for (1..n + 1) |i| {
        const r = &routes[i];
        if (ct_route_valid(r, count) == 0 or side[i] < 0 or side[i] > count) return 0;
        graph.connect(i, r.target);
        graph.connect(@intCast(side[i]), @intCast(i));
        for (r.sends()) |s| graph.connect(i, s.dest);
    }
    var end: usize = 0;
    for (1..n + 1) |i| {
        if (graph.incoming[i] != 0) continue;
        order[end] = @intCast(i);
        end += 1;
    }
    var cursor: usize = 0;
    while (cursor < end) : (cursor += 1) {
        var iter = graph.targets[@intCast(order[cursor])].iterator(.{});
        while (iter.next()) |i| {
            graph.incoming[i] -= 1;
            if (graph.incoming[i] != 0) continue;
            order[end] = @intCast(i);
            end += 1;
        }
    }
    return @intFromBool(end == n);
}

export fn ct_route_add(r: *const Route, bus: [*]f64, channels: i32, ch: i32, pre: f64, post: f64) void {
    if (r.target >= 0) bus[@intCast(r.target * channels + ch)] += post;
    for (r.sends()) |s| bus[@intCast(s.dest * channels + ch)] += s.scale * (if (s.pre != 0) pre else post);
}

export fn ct_route_weight(r: *const Route, weights: [*]const f64, gain: f64) f64 {
    var result: f64 = if (r.target >= 0) gain * weights[@intCast(r.target)] else 0;
    for (r.sends()) |s| result += s.scale * (if (s.pre != 0) @as(f64, 1) else gain) * weights[@intCast(s.dest)];
    return result;
}

test "parallel sends share a dependency but each contributes, cycles fail" {
    const sends = [_]routing.Send{ .{ .dest = 2, .pre = 1, .scale = 0.25 }, .{ .dest = 2, .pre = 0, .scale = 0.5 } };
    const routes = [_]Route{ .{}, .{ .target = 2, .ns = sends.len, .send = &sends }, .{} };
    var order: [2]i32 = undefined;
    try std.testing.expect(ct_route_order(&routes, &.{ 0, 0, 0 }, 2, &order) == 1 and order[0] == 1 and order[1] == 2);
    try std.testing.expect(ct_route_order(&routes, &.{ 0, 2, 0 }, 2, &order) == 0);
    var bus: [3]f64 = @splat(0);
    ct_route_add(&routes[1], &bus, 1, 0, 1, 2);
    try std.testing.expect(bus[2] == 3.25 and ct_route_weight(&routes[1], &.{ 0, 0, 1 }, 2) == bus[2]);
}
