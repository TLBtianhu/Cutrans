const std = @import("std");

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const opt = b.standardOptimizeOption(.{});
    const nui = b.dependency("nanoui", .{ .target = target, .optimize = opt }).module("nanoui");
    const inspector = b.createModule(.{
        .root_source_file = b.path("src/ui/panel.zig"),
        .target = target,
        .optimize = opt,
        .strip = opt != .debug,
        .imports = &.{.{ .name = "nanoui", .module = nui }},
    });
    const session = b.createModule(.{
        .root_source_file = b.path("src/host/session.zig"),
        .target = target,
        .optimize = opt,
        .strip = opt != .debug,
        .link_libc = true,
    });
    const root = b.createModule(.{
        .root_source_file = b.path("src/desktop/main.zig"),
        .target = target,
        .optimize = opt,
        .strip = opt != .debug,
        .imports = &.{
            .{ .name = "nanoui", .module = nui },
            .{ .name = "inspector", .module = inspector },
            .{ .name = "session", .module = session },
        },
    });
    if (target.result.os.tag == .macos) root.linkFramework("AudioToolbox", .{});
    const exe = b.addExecutable(.{ .root_module = root, .name = "cutrans" });
    b.installArtifact(exe);
    const headless = b.createModule(.{
        .root_source_file = b.path("src/host/main.zig"),
        .target = target,
        .optimize = opt,
        .strip = opt != .debug,
        .link_libc = true,
    });
    if (target.result.os.tag == .macos) headless.linkFramework("AudioToolbox", .{});
    b.installArtifact(b.addExecutable(.{ .root_module = headless, .name = "cutrans-headless" }));
    const check = b.addRunArtifact(exe);
    check.addArg("--version");
    b.step("test", "Check the installed NanoUI entry point").dependOn(&check.step);
    const run = b.addRunArtifact(exe);
    run.addPassthruArgs();
    b.step("run", "Open a composition in NanoUI").dependOn(&run.step);
}
