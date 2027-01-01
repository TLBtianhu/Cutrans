// POSIX threads on macOS. All launched threads are joined in the entry point.
pub const Handle = *anyopaque;
pub extern fn pthread_create(*Handle, ?*const anyopaque, *const fn (?*anyopaque) callconv(.c) ?*anyopaque, ?*anyopaque) c_int;
pub extern fn pthread_join(Handle, ?*?*anyopaque) c_int;
pub extern fn usleep(micros: c_uint) c_int;
