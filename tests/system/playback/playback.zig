//! Wall-clocked probe of the same Session, producer and consumer as NanoUI.
//! The simulated sink uses its own thread and never opens a system device.
const std = @import("std");
const host = @import("session");
const audio = host.playback;
const j = host.j;
const second = std.time.ns_per_s;

fn waitUntil(io: std.Io, target: u64) !void {
    const n = audio.now(io);
    if (target > n) try std.Io.sleep(io, .fromNanoseconds(target - n), .awake);
}

const Simulated = struct {
    thread: std.Thread = undefined,
    quit: std.atomic.Value(bool) = .init(false),

    fn open(ctx: ?*anyopaque, q: *audio.Queue) !*anyopaque {
        const s: *Simulated = @ptrCast(@alignCast(ctx.?));
        s.thread = try std.Thread.spawn(.{}, consume, .{ s, q });
        return s;
    }

    fn close(ctx: *anyopaque) void {
        const s: *Simulated = @ptrCast(@alignCast(ctx));
        s.quit.store(true, .release);
        s.thread.join();
    }

    fn consume(self: *Simulated, q: *audio.Queue) void {
        var out: [256]audio.Frame = undefined;
        const first = audio.now(q.io);
        var callbacks: u64 = 0;
        while (!self.quit.load(.acquire)) {
            q.pull(&out);
            callbacks += 1;
            waitUntil(q.io, first + callbacks * (second * out.len) / audio.rate) catch return;
        }
    }
};

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const argv = try init.minimal.args.toSlice(a);
    if (argv.len != 10 and argv.len != 12) return error.ExpectedProbeOptions;
    const home = init.environ_map.get("CUTRANS_HOME") orelse return error.ExpectedTestHome;
    const runtime = init.environ_map.get("CUTRANS_RUNTIME") orelse return error.ExpectedRuntime;
    var session = try host.Session.init(init.io, a, home, runtime);
    defer session.deinit();
    var detail: ?j.S = null;
    errdefer if (detail) |s| std.log.err("{s}", .{s});
    const env = try j.obj(a, .{ .environment = j.string(argv[1]) });
    const id = try std.fmt.parseInt(i64, argv[2], 10);
    const start = try std.fmt.parseFloat(f64, argv[3]);
    const duration = try std.fmt.parseInt(u64, argv[4], 10);
    const simulated = j.eq(argv[5], "simulated");
    const edit_after = try std.fmt.parseInt(u64, argv[7], 10);
    const fixture = argv.len == 12;
    if (fixture) {
        for (argv[10..]) |path|
            _ = try session.call(a, "install", try j.obj(a, .{ .path = j.string(path) }), &detail);
        _ = try session.call(a, "env.create", env, &detail);
    }
    const space = try j.str(try session.call(a, "open", env, &detail), "space");
    if (fixture) _ = try session.call(a, "create", try j.obj(a, .{
        .space = j.string(space),
        .plugin = j.string("test.tone"),
    }), &detail);
    const state = try session.call(a, "state", try j.obj(a, .{ .space = j.string(space) }), &detail);
    var revision = (try j.field(state, "revision")).integer;

    var sim: Simulated = .{};
    var p: audio.Playback = .{ .meter = true, .silent = j.eq(argv[6], "silent") };
    defer p.deinit();
    if (simulated) p.output = .{ .context = &sim, .open = Simulated.open, .close = Simulated.close };
    try p.pump(&session, space, id, revision, start);
    const begin = audio.now(init.io);
    const started = p.queue.?.started_ns;
    var edit: ?u64 = null;
    // Sleep between commands. No UI loop, transport polling or timer may
    // drive the producer during this interval.
    if (edit_after < duration) {
        try waitUntil(init.io, begin + edit_after);
        var patches = std.json.Array.init(a);
        try patches.append(try j.obj(a, .{
            .op = j.string("replace"),
            .path = j.string(argv[8]),
            .value = j.V{ .float = try std.fmt.parseFloat(f64, argv[9]) },
        }));
        const args = try j.obj(a, .{
            .space = j.string(space),
            .id = j.int(id),
            .revision = j.int(revision),
            .patches = j.V{ .array = patches },
        });
        edit = audio.now(init.io) - started;
        const result = try session.call(a, "patch", args, &detail);
        revision = (try j.field(result, "revision")).integer;
        try p.pump(&session, space, id, revision, start);
    }
    try waitUntil(init.io, begin + duration);
    p.stop();
    const r = p.stats();
    if (r.callbacks == 0) return error.NoAudioCallbacks;
    const latency = if (edit != null and r.first_update_ns != null) r.first_update_ns.? - edit.? else null;
    const report = try std.json.Stringify.valueAlloc(a, .{
        .backend = argv[5],
        .silent = p.silent,
        .rate = audio.rate,
        .revision = revision,
        .start = start,
        .callbacks = r.callbacks,
        .output_frames = r.output_frames,
        .underruns = r.underruns,
        .missing_frames = r.missing_frames,
        .max_gap_frames = r.max_gap_frames,
        .peak = r.peak,
        .max_pump_ns = r.max_pump_ns,
        .max_callback_ns = r.max_callback_ns,
        .producer_ns = r.producer_ns,
        .first_render_ns = r.first_render_ns,
        .first_block_ns = r.first_block_ns,
        .started_ns = r.started_ns,
        .device_generation = r.device_generation,
        .device_reused = r.device_reused,
        .device_attached_ns = r.device_attached_ns,
        .device = try session.playback_hub.deviceReport(a),
        .stopped_ns = r.stopped_ns,
        .first_callback_ns = r.first_callback_ns,
        .first_signal_ns = r.first_signal_ns,
        .first_update_frame = r.first_update_frame,
        .checksum = r.checksum,
        .blocks = r.blocks,
        .switches = r.switches,
        .max_render_ns = r.max_render_ns,
        .edit_to_signal_ns = latency,
    }, .{});
    try std.Io.File.stdout().writeStreamingAll(init.io, report);
    try std.Io.File.stdout().writeStreamingAll(init.io, "\n");
}
