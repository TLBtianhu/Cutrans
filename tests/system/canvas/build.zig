const std = @import("std");

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const opt = b.standardOptimizeOption(.{});
    const nui = b.dependency("nanoui", .{ .target = target, .optimize = opt }).module("nanoui");
    const host = b.createModule(.{ .root_source_file = b.path("../../../src/host/session.zig") });
    const recorder = b.createModule(.{
        .root_source_file = b.path("record.zig"),
        .imports = &.{.{ .name = "host", .module = host }},
    });
    inline for (.{ false, true }) |live| {
        const session = if (live) host else recorder;
        const canvas = b.createModule(.{
            .root_source_file = b.path("../../../src/desktop/canvas.zig"),
            .imports = &.{
                .{ .name = "nanoui", .module = nui },
                .{ .name = "session", .module = session },
            },
        });
        const tests = b.addTest(.{
            .root_module = b.createModule(.{
                .root_source_file = b.path(if (live) "live.zig" else "test.zig"),
                .target = target,
                .optimize = opt,
                .imports = &.{
                    .{ .name = "nanoui", .module = nui },
                    .{ .name = "canvas", .module = canvas },
                    .{ .name = "session", .module = session },
                },
            }),
        });
        if (live and target.result.os.tag == .macos) tests.root_module.linkFramework("AudioToolbox", .{});
        const run = b.addRunArtifact(tests);
        run.has_side_effects = true;
        const step = if (live) b.step("live", "Check two observers and a player on the installed SDK dial") else b.step("test", "Verify canvas pixels, sampling and gesture ownership");
        step.dependOn(&run.step);
    }
}
