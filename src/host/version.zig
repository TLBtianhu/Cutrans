const std = @import("std");
pub const build = 116;
pub const version = "0.49.0";
pub const banner = std.fmt.comptimePrint("Cutrans {s} ({d})\n", .{ version, build });
