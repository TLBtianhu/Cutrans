const std = @import("std");
pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const opt = b.standardOptimizeOption(.{});
    const nui = b.dependency("nanoui", .{ .target = target, .optimize = opt }).module("nanoui");
    const panel = b.createModule(.{
        .root_source_file = b.path("../../../src/ui/panel.zig"),
        .target = target,
        .optimize = opt,
        .imports = &.{.{ .name = "nanoui", .module = nui }},
    });
    // Schema, patching and snapshots share one set of validation helpers.
    const host = b.createModule(.{ .root_source_file = b.path("../../../src/host/session.zig"), .target = target, .optimize = opt, .link_libc = true });
    const root = b.createModule(.{
        .root_source_file = b.path("demo.zig"),
        .target = target,
        .optimize = opt,
        .imports = &.{
            .{ .name = "nanoui", .module = nui },
            .{ .name = "inspector", .module = panel },
            .{ .name = "session", .module = host },
        },
    });
    const exe = b.addExecutable(.{ .root_module = root, .name = "cutrans-panels" });
    b.installArtifact(exe);
    const tests = b.addTest(.{ .root_module = root });
    const check = b.addRunArtifact(tests);
    check.has_side_effects = true;
    b.step("test", "Inspect runtime schemas, gestures and snapshots").dependOn(&check.step);
    const rows = b.createModule(.{
        .root_source_file = b.path("../desktop/nanoui_list_probe.zig"),
        .target = target,
        .optimize = opt,
        .imports = &.{
            .{ .name = "session", .module = host },
            .{ .name = "inspector", .module = panel },
            .{ .name = "nanoui", .module = nui },
        },
    });
    const bench = b.addExecutable(.{ .root_module = rows, .name = "rows", .use_llvm = true });
    b.step("rows", "Build the offscreen inspector benchmark").dependOn(&b.addInstallArtifact(bench, .{}).step);
    const regression = b.addRunArtifact(b.addTest(.{ .root_module = rows }));
    regression.has_side_effects = true;
    b.step("test-rows", "Check immutable row identity and lazy bindings").dependOn(&regression.step);
}
