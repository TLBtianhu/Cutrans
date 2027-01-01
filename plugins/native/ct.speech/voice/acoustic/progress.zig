//! Deliver callbacks inline on the worker. A callback error, including
//! error.Cancelled, discards the in-progress result and releases scratch.
pub const Progress = struct {
    ptr: *anyopaque,
    notify: *const fn (*anyopaque, []const u8, u32, u32) anyerror!void,
};

pub fn report(sink: ?Progress, label: []const u8, done: usize, total: usize) !void {
    if (sink) |p| try p.notify(p.ptr, label, @intCast(done), @intCast(total));
}
