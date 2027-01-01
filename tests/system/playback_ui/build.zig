const std = @import("std");

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const opt = b.standardOptimizeOption(.{});
    const nui = b.dependency("nanoui", .{ .target = target, .optimize = opt }).module("nanoui");
    const session = b.createModule(.{
        .root_source_file = b.path("source.zig"),
        .imports = &.{.{ .name = "host", .module = b.createModule(.{ .root_source_file = b.path("../../../src/host/session.zig") }) }},
    });
    const inspector = b.createModule(.{
        .root_source_file = b.path("../../../src/ui/panel.zig"),
        .imports = &.{.{ .name = "nanoui", .module = nui }},
    });
    const waveform = b.createModule(.{
        .root_source_file = b.path("../../../src/desktop/waveform.zig"),
        .imports = &.{
            .{ .name = "nanoui", .module = nui },
            .{ .name = "session", .module = session },
            .{ .name = "inspector", .module = inspector },
        },
    });
    const tests = b.addTest(.{
        .root_module = b.createModule(.{
            .root_source_file = b.path("test.zig"),
            .target = target,
            .optimize = opt,
            .imports = &.{
                .{ .name = "nanoui", .module = nui },
                .{ .name = "waveform", .module = waveform },
                .{ .name = "session", .module = session },
            },
        }),
    });
    const run = b.addRunArtifact(tests);
    run.has_side_effects = true;
    b.step("test", "Check waveform caching, timing and stereo lanes").dependOn(&run.step);
}
