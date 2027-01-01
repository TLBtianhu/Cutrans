//! 在推理所在的工作线程同步调用。回调返回错误就终止本句并释放临时缓冲区。
pub const Progress = struct {
    ptr: *anyopaque,
    stop: ?*@import("std").atomic.Value(bool) = null,
    notify: *const fn (*anyopaque, []const u8, u32, u32) anyerror!void,
};

pub fn report(sink: ?Progress, label: []const u8, done: usize, total: usize) !void {
    if (sink) |p| try p.notify(p.ptr, label, @intCast(done), @intCast(total));
}
