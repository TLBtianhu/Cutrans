const std = @import("std");
pub const build = 109;
pub const version = "0.46.0";
pub const banner = std.fmt.comptimePrint("Cutrans {s} ({d})\n", .{ version, build });
