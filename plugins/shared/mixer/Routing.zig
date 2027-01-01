//! The mixer uses the same ABI declarations as ct.route.
pub const Send = extern struct { dest: i32, pre: i32, scale: f64 };
pub const Route = extern struct {
    target: i32 = 0,
    ns: i32 = 0,
    send: ?[*]const Send = null,

    pub fn sends(r: Route) []const Send {
        return if (r.ns == 0) &.{} else r.send.?[0..@intCast(r.ns)];
    }
};
pub extern fn ct_route_valid(route: *const Route, count: i32) i32;
pub extern fn ct_route_order(groups: [*]const Route, side: [*]const i32, count: i32, order: [*]i32) i32;
pub extern fn ct_route_add(route: *const Route, bus: [*]f64, channels: i32, ch: i32, pre: f64, post: f64) void;
pub extern fn ct_route_weight(route: *const Route, weights: [*]const f64, gain: f64) f64;
