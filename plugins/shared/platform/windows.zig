//! Explicit OS entry avoids a Zig thread-local block in the plugin bitcode.
extern "kernel32" fn CreateThread(?*anyopaque, usize, *const fn (?*anyopaque) callconv(.winapi) u32, ?*anyopaque, u32, ?*u32) callconv(.winapi) ?*anyopaque;
extern "kernel32" fn WaitForSingleObject(*anyopaque, u32) callconv(.winapi) u32;
extern "kernel32" fn CloseHandle(*anyopaque) callconv(.winapi) i32;

pub const Thread = struct {
    handle: *anyopaque,
    pub fn start(comptime work: fn (*anyopaque) void, context: *anyopaque) ?Thread {
        const entry = struct {
            fn run(raw: ?*anyopaque) callconv(.winapi) u32 {
                work(raw.?);
                return 0;
            }
        }.run;
        return .{ .handle = CreateThread(null, 0, entry, context, 0, null) orelse return null };
    }
    pub fn join(t: Thread) void {
        _ = WaitForSingleObject(t.handle, 0xffffffff);
        _ = CloseHandle(t.handle);
    }
};

extern "kernel32" fn Sleep(u32) callconv(.winapi) void;
pub fn sleepMs(ms: u32) void {
    Sleep(ms);
}
