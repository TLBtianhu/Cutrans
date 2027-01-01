//! Exercise the real panel without creating a visible window or opening an audio device.
const std = @import("std");
const ui = @import("nanoui").ui;
const host = @import("session");
const j = host.j;
const Tasks = @import("task_panel").Tasks;
const expect = std.testing.expect;

const QueuePtr = @typeInfo(@FieldType(@FieldType(Tasks, "audio"), "queue")).optional.child;

const Fake = struct {
    var heard = false;
    var closed = false;

    fn open(_: ?*anyopaque, q: QueuePtr) !*anyopaque {
        var frames: [64][2]f32 = undefined;
        q.pull(&frames);
        try expect(frames[0][0] == 0.5 and frames[0][1] == 0.5);
        heard = true;
        return q;
    }

    fn close(_: *anyopaque) void {
        closed = true;
    }
};

const Window = struct {
    session: *host.Session,
    space: j.S,
    tasks: Tasks = .{},
    tester: ui.Tester = undefined,
    failure: ?anyerror = null,

    fn view(w: *Window, c: *ui.Context) void {
        const page = ui.div(c).sizeFull().bg(.hex(0x191b20));
        defer page.end();
        w.tasks.show(c, w.session, w.space) catch |err| {
            w.failure = err;
        };
    }

    fn check(w: *Window, label: j.S) !void {
        w.tester.settle(0.1);
        if (w.failure) |err| return err;
        if (!w.tester.hasText(label)) {
            std.log.err("找不到 {s}", .{label});
            return error.NoLabel;
        }
    }

    fn call(w: *Window, op: j.S, args: anytype) !j.V {
        const a = w.session.permanent;
        var data = try j.obj(a, args);
        try data.object.put(a, "space", j.string(w.space));
        var detail: ?j.S = null;
        errdefer if (detail) |message| std.log.err("{s}", .{message});
        return w.session.call(a, op, data, &detail);
    }

    fn start(w: *Window, n: i64, action: j.S, steps: i64, expected: j.S) !j.S {
        const a = w.session.permanent;
        const params = if (steps != 0) try j.obj(a, .{ .steps = j.int(steps) }) else j.empty;
        const out = try w.call("job.start", .{ .id = j.int(n), .name = j.string(action), .args = params });
        for (0..1000) |_| {
            const info = try w.call("job.status", .{ .job = try j.field(out, "job") });
            if (j.eq(try j.str(info, "status"), expected)) {
                w.tester.frame();
                return j.str(out, "job");
            }
            if (j.get(info, "error")) |msg| {
                std.log.err("任务失败 {s}", .{msg.string});
                return error.TaskFailed;
            }
            try std.Io.sleep(w.session.io, .fromMilliseconds(5), .awake);
        }
        return error.Timeout;
    }
};

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    const home = init.environ_map.get("CUTRANS_HOME") orelse return error.MissingHome;
    const runtime = init.environ_map.get("CUTRANS_RUNTIME") orelse return error.MissingRuntime;
    const proof = init.environ_map.get("CUTRANS_PROOF_DIR") orelse return error.MissingProof;
    var s = try host.Session.init(init.io, a, home, runtime);
    defer s.deinit();
    var detail: ?j.S = null;
    for (args[1..]) |path| _ = try s.call(a, "install", try j.obj(a, .{ .path = j.string(path) }), &detail);
    var w = Window{ .session = &s, .space = try j.str(try s.call(a, "blank", j.empty, &detail), "space") };
    defer w.tasks.deinit();
    w.tasks.audio.output = .{ .open = Fake.open, .close = Fake.close };
    const t = &w.tester;
    try t.init(std.heap.page_allocator, .init(&w, Window.view), .{ .width = 346, .height = 398, .scale = 2 });
    defer t.deinit();
    try w.check("暂无后台任务");
    try t.activateId("runtime/resources");
    try w.check("音频设备");
    try w.check("使用中 0");
    try w.check("销毁中 0");
    try w.check("外部估计");
    try t.activateId("runtime/instances");
    try w.check("当前没有插件实例");
    try t.activateId("runtime/memory");
    try w.check("调用临时内存");
    try w.check("投影缓存");
    try t.screenshot(try a.print("{s}/runtime-memory.png", .{proof}));
    try t.activateId("runtime/overview");
    try t.activateId("runtime/trim");
    try w.check("上次清理释放了 0 个实例");
    try t.screenshot(try a.print("{s}/runtime-empty.png", .{proof}));
    try t.activateId("runtime/back");
    try w.check("暂无后台任务");
    try expect((try j.field(try w.call("state", .{}), "revision")).integer == 0);
    _ = try w.call("create", .{ .plugin = j.string("demo.jobs") });
    const cancelled = try w.start(1, "bake", 60, "running");
    try w.check("取消");
    try t.clickText("取消");
    try w.check("已取消");
    const baked = try w.start(1, "bake", 1, "ready");
    try w.check("待采纳");
    try t.screenshot(try a.print("{s}/tasks.png", .{proof}));
    try t.clickText("预览");
    try w.check("返回");
    try w.check("result");
    try expect((try j.field(try w.call("state", .{}), "revision")).integer == 1);
    try t.clickText("采纳");
    try w.check("已采纳");
    const saved = try w.call("state", .{});
    try expect((try j.field(saved, "revision")).integer == 2);
    try expect((try j.field(saved, "assets")).object.count() == 2);
    try std.testing.expectError(error.AmbiguousTarget, t.clickText("移除记录"));
    try expect((try j.field(try w.call("job.list", .{}), "jobs")).array.items.len == 2);
    try t.activateId(try a.print("job/{s}/discard", .{baked}));
    const remaining = try j.list(try j.field(try w.call("job.list", .{}), "jobs"));
    try expect(remaining.len == 1 and j.eq(try j.str(remaining[0], "job"), cancelled));
    _ = try w.call("create", .{ .plugin = j.string("test.proof") });
    _ = try w.start(4, "make", 0, "ready");
    try w.check("预览");
    try t.clickText("预览");
    try w.check("返回");
    try expect(w.tasks.preview.channels == 1 and w.tasks.preview.picture.?.display().len == 480 * 270 * 4);
    try expect(w.tasks.preview.peaks[0] == 0.5 and w.tasks.preview.picture.?.display()[2] == 200);
    try t.screenshot(try a.print("{s}/tasks-preview.png", .{proof}));
    try t.clickText("+1 秒");
    try w.check("1.00 s");
    try expect(w.tasks.preview.picture.?.display()[2] == 50);
    try t.clickText("试听");
    try w.check("停止");
    try expect(Fake.heard and !Fake.closed);
    try t.clickText("返回");
    try expect(Fake.closed);
    try w.check("待采纳");
    try t.clickText("丢弃结果");
    try w.check("已取消");
    const left = try j.list(try j.field(try w.call("job.list", .{}), "jobs"));
    try expect(left.len == 1 and j.eq(try j.str(left[0], "job"), cancelled));
    try expect((try j.field(try w.call("state", .{}), "revision")).integer == 3);
    std.debug.print("PASS jobs UI: cancel, preview, adopt, discard, AV seek, simulated audio device, return\n", .{});
}
