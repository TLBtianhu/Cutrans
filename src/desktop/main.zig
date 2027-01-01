//! Open one editable composition against the same Session as MCP and CUT.
//! The window never receives a writable snapshot or a path to its files.
const std = @import("std");
const nui = @import("nanoui");
const host = @import("session");
const j = host.j;
const Editor = @import("editor.zig").Editor;

const usage =
    \\cutrans                                   Open the NanoUI desktop
    \\cutrans --studio --environment NAME [--id ID] [--silent]
    \\cutrans mcp [--isolated | --attach]       JSON-RPC over stdio
    \\cutrans run [--isolated | --attach]       One command per line
    \\cutrans serve                             Start an editing runtime
    \\cutrans frontend PACKAGE [ARGS...]         Run an independent client
    \\cutrans
    \\    --environment NAME [--install /absolute/package.cti]... (--id ID | --create PLUGIN)
    \\    [--nanoui-hidden | --nanoui-snapshot=FILE.png]
    \\--create creates the environment if missing, then adds a new composition.
    \\--id opens an existing composition without creating any.
    \\
;

const Options = struct {
    environment: j.S = "",
    archives: std.ArrayList(j.S) = .empty,
    create: ?j.S = null,
    id: ?i64 = null,

    fn parse(a: j.A, args: []const j.S) !Options {
        var opts: Options = .{};
        var i: usize = 0;
        while (i < args.len) : (i += 1) {
            const key = args[i];
            if (std.mem.startsWith(u8, key, "--nanoui-")) continue;
            i += 1;
            if (i == args.len or args[i].len == 0) return error.MissingArgument;
            const arg = args[i];
            if (j.eq(key, "--environment") and opts.environment.len == 0) {
                opts.environment = arg;
            } else if (j.eq(key, "--install")) {
                if (!std.fs.path.isAbsolute(arg)) return error.ExpectedAbsolutePath;
                try opts.archives.append(a, arg);
            } else if (j.eq(key, "--create") and opts.create == null) {
                opts.create = arg;
            } else if (j.eq(key, "--id") and opts.id == null) {
                opts.id = try j.id(j.int(try std.fmt.parseInt(i64, arg, 10)));
            } else return error.InvalidArgument;
        }
        if (opts.environment.len == 0 or (opts.create == null) == (opts.id == null))
            return error.InvalidArgument;
        return opts;
    }

    fn open(opts: Options, session: *host.Session) !Editor {
        var tmp = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        defer tmp.deinit();
        const a = tmp.allocator();
        var detail: ?j.S = null;
        errdefer if (detail) |message| std.log.err("{s}", .{message});
        for (opts.archives.items) |file| {
            errdefer std.log.err("加载插件失败 {s}", .{file});
            _ = try session.call(a, "install", try j.obj(a, .{ .path = j.string(file) }), &detail);
        }
        const args = try j.obj(a, .{ .environment = j.string(opts.environment) });
        const opened = session.call(a, "open", args, &detail) catch |err| blk: {
            if (opts.create == null or err != error.FileNotFound) return err;
            _ = try session.call(a, "env.create", args, &detail);
            break :blk try session.call(a, "open", args, &detail);
        };
        const space = try j.str(opened, "space");
        const id = opts.id orelse blk: {
            const created = try session.call(a, "create", try j.obj(a, .{
                .space = j.string(space),
                .plugin = j.string(opts.create.?),
            }), &detail);
            break :blk try j.id(try j.field(created, "id"));
        };
        return Editor.init(session, space, id);
    }
};

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    if (args.len == 2 and j.eq(args[1], "--help"))
        return std.Io.File.stdout().writeStreamingAll(init.io, usage);
    if (try host.cli(init, args)) return;
    var inspector = false;
    var studio = false;
    for (args[1..]) |arg| {
        if (j.eq(arg, "--id") or j.eq(arg, "--create")) inspector = true;
        if (j.eq(arg, "--studio")) studio = true;
    }
    const home = try host.paths.profile(init);
    const runtime = try host.paths.runtime(init);
    // The desktop command thread allocates long-lived spaces and versions.
    // Never share its arena with NanoUI or the process argument allocator.
    var memory = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer memory.deinit();
    var session = try host.Session.init(init.io, memory.allocator(), home, runtime);
    defer session.deinit();
    if (!inspector or studio) {
        try @import("studio.zig").run(init, &session, args[1..], runtime);
        return session.flushAll();
    }
    const opts = Options.parse(a, args[1..]) catch |err| {
        std.debug.print("{s}", .{usage});
        return err;
    };
    var editor = try opts.open(&session);
    defer editor.deinit();
    const app = try nui.App.create(init, .{ .name = "Cutrans" });
    defer app.destroy();
    var gate: std.Io.Mutex = .init;
    session.gate = &gate;
    defer session.gate = null;
    var scheduler: @import("observation.zig").Pool = undefined;
    try scheduler.start(init.io, app.flags.hidden);
    defer scheduler.stop();
    var view = nui.ui.View.init(&editor, Editor.view);
    if (app.flags.hidden) view.after_frame = Editor.afterFrame;
    const window = try app.newWindow(.{
        .title = try a.print("Cutrans · {s}", .{opts.environment}),
        .width = 456,
        .height = 512,
        .min_width = 310,
        .min_height = 340,
        .content = .{ .view = view },
    });
    if (app.flags.hidden and app.flags.snapshot == null) {
        const surface = window.surface orelse return error.NoNativeSurface;
        surface.frame();
        surface.frame();
        // Hidden inspectors have no event loop. Drain the actual observations
        // before collecting the status line, giving up on a stuck plugin.
        for (0..5000) |_| {
            if (editor.saved.work.task == null and editor.overlay.work.task == null) break;
            surface.frame();
        }
        if (surface.ctx.nodes.items.len == 0) return error.EmptyWindow;
    } else {
        try app.run();
    }
    gate.lockUncancelable(session.io);
    defer gate.unlock(session.io);
    try session.flushAll();
    if (app.flags.hidden) try editor.report(a, init.io);
}
