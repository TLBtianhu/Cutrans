//! POSIX threads by themselves. The portable layer keeps thread local
//! storage, which a package cannot have.
extern "c" fn pthread_create(*usize, ?*const anyopaque, *const fn (?*anyopaque) callconv(.c) ?*anyopaque, ?*anyopaque) c_int;
extern "c" fn pthread_join(usize, ?*?*anyopaque) c_int;

pub const Thread = struct {
    id: usize,
    /// Null when no thread is available. The caller then does the work itself.
    pub fn start(comptime work: fn (*anyopaque) void, context: *anyopaque) ?Thread {
        const entry = struct {
            fn run(raw: ?*anyopaque) callconv(.c) ?*anyopaque {
                work(raw.?);
                return null;
            }
        }.run;
        var id: usize = 0;
        return if (pthread_create(&id, null, entry, context) == 0) .{ .id = id } else null;
    }
    pub fn join(t: Thread) void {
        _ = pthread_join(t.id, null);
    }
};

extern "c" fn usleep(c_uint) c_int;
pub fn sleepMs(ms: u32) void {
    var left = ms;
    while (left > 0) {
        const step = @min(left, 999);
        _ = usleep(step * 1000);
        left -= step;
    }
}
