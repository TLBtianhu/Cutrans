//! Same spelling as pack.py, the package catalogue and the SDK bundle.
//! Unsupported targets cannot silently borrow a different platform's ABI.
const std = @import("std");
const builtin = @import("builtin");
const S = []const u8;

pub const current: ?S = if (builtin.cpu.arch.endian() == .little and @sizeOf(usize) == 8) switch (builtin.os.tag) {
    .macos => if (builtin.cpu.arch == .aarch64) "aarch64-macos" else null,
    .linux => if (builtin.abi == .gnu) switch (builtin.cpu.arch) {
        .aarch64 => "aarch64-linux-gnu",
        .x86_64 => "x86_64-linux-gnu",
        else => null,
    } else null,
    .windows => if (builtin.cpu.arch == .x86_64 and builtin.abi == .msvc) "x86_64-windows-msvc" else null,
    else => null,
} else null;

pub fn supports(name: S) bool {
    if (std.mem.eql(u8, name, "any")) return true;
    const native = current orelse return false;
    return std.mem.eql(u8, name, native) or std.mem.eql(u8, name, "portable64");
}

pub const extension = switch (builtin.os.tag) {
    .macos => ".dylib",
    .windows => ".dll",
    else => ".so",
};
pub const compiler = if (builtin.os.tag == .windows) "cutrans-llvm.dll" else "libcutrans-llvm" ++ extension;

test "catalogue selection is exact" {
    try std.testing.expect(supports("any"));
    try std.testing.expect(!supports("macos-arm64"));
    try std.testing.expect(!supports("portable"));
    try std.testing.expectEqual(current != null, supports("portable64"));
    var count: usize = 0;
    for ([_]S{ "aarch64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu", "x86_64-windows-msvc" }) |s|
        count += @intFromBool(supports(s));
    try std.testing.expectEqual(@as(usize, @intFromBool(current != null)), count);
}
