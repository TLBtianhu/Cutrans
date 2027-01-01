//! Source module for target-specific worker threads. A worker cannot touch
//! the host's call table. Join it before dropping the caller's task storage.
const api = switch (@import("builtin").os.tag) {
    .windows => @import("windows.zig"),
    .linux, .macos => @import("posix.zig"),
    else => @compileError("Missing thread implementation for this target"),
};

pub const Thread = api.Thread;
pub const sleepMs = api.sleepMs;
