// Avoid importing std.c's writable Mach header shim into a linked library.
extern "c" fn dlopen(path: [*:0]const u8, mode: c_int) ?*anyopaque;
pub extern "c" fn dlclose(image: *anyopaque) c_int;
pub extern "c" fn dlsym(image: *anyopaque, name: [*:0]const u8) ?*anyopaque;

pub fn open(path: [*:0]const u8) ?*anyopaque {
    const now = 0x2;
    const local = 0x4;
    return dlopen(path, now | local);
}
