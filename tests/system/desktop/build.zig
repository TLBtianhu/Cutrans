const std = @import("std");

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const opt = b.standardOptimizeOption(.{});
    const nui = b.dependency("nanoui", .{ .target = target, .optimize = opt }).module("nanoui");
    const inspector = b.createModule(.{
        .root_source_file = b.path("../../../src/ui/panel.zig"),
        .target = target,
        .optimize = opt,
        .imports = &.{.{ .name = "nanoui", .module = nui }},
    });
    const session = b.createModule(.{
        .root_source_file = b.path("../../../src/host/session.zig"),
        .target = target,
        .optimize = opt,
        .link_libc = true,
    });
    const root = b.createModule(.{
        .root_source_file = b.path("../../../src/desktop/main.zig"),
        .target = target,
        .optimize = opt,
        .imports = &.{
            .{ .name = "nanoui", .module = nui },
            .{ .name = "inspector", .module = inspector },
            .{ .name = "session", .module = session },
        },
    });
    if (target.result.os.tag == .macos) root.linkFramework("AudioToolbox", .{});
    const exe = b.addExecutable(.{ .root_module = root, .name = "cutrans-desktop" });
    b.installArtifact(exe);
    const headless = b.createModule(.{
        .root_source_file = b.path("../../../src/host/main.zig"),
        .target = target,
        .optimize = opt,
        .link_libc = true,
    });
    if (target.result.os.tag == .macos) headless.linkFramework("AudioToolbox", .{});
    b.installArtifact(b.addExecutable(.{ .root_module = headless, .name = "cutrans-headless" }));
    const run = b.addRunArtifact(exe);
    run.addPassthruArgs();
    b.step("run", "Open a composition in NanoUI").dependOn(&run.step);

    const editor = b.createModule(.{
        .root_source_file = b.path("../../../src/desktop/editor.zig"),
        .target = target,
        .optimize = opt,
        .imports = &.{
            .{ .name = "nanoui", .module = nui },
            .{ .name = "inspector", .module = inspector },
            .{ .name = "session", .module = session },
        },
    });
    if (target.result.os.tag == .macos) editor.linkFramework("AudioToolbox", .{});
    const observers = b.addExecutable(.{
        .name = "cutrans-observers",
        .root_module = b.createModule(.{
            .root_source_file = b.path("observers.zig"),
            .target = target,
            .optimize = opt,
            .imports = &.{
                .{ .name = "nanoui", .module = nui },
                .{ .name = "inspector_editor", .module = editor },
                .{ .name = "session", .module = session },
            },
        }),
    });
    const pair = b.addInstallArtifact(observers, .{});
    b.step("observers", "Build the shared-session inspector probe").dependOn(&pair.step);

    const panel = b.createModule(.{
        .root_source_file = b.path("../../../src/desktop/task_list.zig"),
        .target = target,
        .optimize = opt,
        .imports = &.{
            .{ .name = "nanoui", .module = nui },
            .{ .name = "inspector", .module = inspector },
            .{ .name = "session", .module = session },
        },
    });
    if (target.result.os.tag == .macos) panel.linkFramework("AudioToolbox", .{});
    const tasks = b.addExecutable(.{
        .name = "cutrans-tasks",
        .root_module = b.createModule(.{
            .root_source_file = b.path("tasks.zig"),
            .target = target,
            .optimize = opt,
            .imports = &.{
                .{ .name = "nanoui", .module = nui },
                .{ .name = "task_panel", .module = panel },
                .{ .name = "session", .module = session },
            },
        }),
    });
    b.step("tasks", "Build the offscreen task panel probe").dependOn(&b.addInstallArtifact(tasks, .{}).step);

    const lane = b.createModule(.{
        .root_source_file = b.path("../../../src/desktop/observation.zig"),
        .target = target,
        .optimize = opt,
        .imports = &.{
            .{ .name = "nanoui", .module = nui },
            .{ .name = "session", .module = session },
        },
    });
    const scheduling = b.addExecutable(.{
        .name = "cutrans-scheduling",
        .root_module = b.createModule(.{
            .root_source_file = b.path("scheduling.zig"),
            .target = target,
            .optimize = opt,
            .imports = &.{
                .{ .name = "lane", .module = lane },
                .{ .name = "session", .module = session },
            },
        }),
    });
    if (target.result.os.tag == .macos) scheduling.root_module.linkFramework("AudioToolbox", .{});
    b.step("scheduling", "Exercise concurrent desktop requests").dependOn(&b.addInstallArtifact(scheduling, .{}).step);

    // Only the pressure probe may replace the queue under test. The host,
    // NanoUI, session and ordinary scheduling test remain identical.
    const probe = if (b.option([]const u8, "pressure-lane", "Queue under test (absolute path)")) |path| b.createModule(.{
        .root_source_file = .{ .cwd_relative = path },
        .target = target,
        .optimize = opt,
        .imports = &.{
            .{ .name = "nanoui", .module = nui },
            .{ .name = "session", .module = session },
        },
    }) else lane;
    const pressure = b.addExecutable(.{
        .name = "cutrans-pressure",
        .root_module = b.createModule(.{
            .root_source_file = b.path("../scheduling/foreground.zig"),
            .target = target,
            .optimize = opt,
            .imports = &.{
                .{ .name = "nanoui", .module = nui },
                .{ .name = "lane", .module = probe },
                .{ .name = "session", .module = session },
            },
        }),
    });
    if (target.result.os.tag == .macos) pressure.root_module.linkFramework("AudioToolbox", .{});
    b.step("pressure", "Exercise bounded queues with non-cooperative plugins").dependOn(&b.addInstallArtifact(pressure, .{}).step);
}
