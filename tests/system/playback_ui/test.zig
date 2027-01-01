const std = @import("std");
const T = std.testing;
const ui = @import("nanoui").ui;
const host = @import("session");
const Waveform = @import("waveform").Waveform;

const Scene = struct {
    session: host.Session = .{},
    wave: Waveform = .{},
    ruler: @import("waveform").Ruler = .{},
    player: ?[]const u8 = null,
    space: []const u8 = "a",
    rev: i64 = 1,
    time: f64 = 41.32,
    seeks: usize = 0,
    failure: ?anyerror = null,

    fn draw(self: *Scene, c: *ui.Context) void {
        const seek = self.wave.show(c, &self.session, self.space, 1, self.rev, self.time, self.player, &self.ruler, false) catch |err| {
            self.failure = err;
            return;
        };
        if (seek) |time| {
            self.seeks += 1;
            self.time = time;
            c.changed = true;
        }
    }

    fn clickPlot(self: *const Scene, tester: *ui.Tester, fraction: f64) !void {
        const plot = self.ruler.monitor orelse return error.MissingPlot;
        try T.expect(plot.w > 0 and plot.h > 0 and plot.mapping == .linear);
        try T.expectEqual(self.ruler.first, plot.a.?);
        try T.expectEqual(self.ruler.first + self.ruler.span(), plot.b.?);
        tester.click(@floatCast(plot.x + fraction * plot.w), @floatCast(plot.y + 0.5 * plot.h));
    }
};

fn capture(t: *ui.Tester, label: []const u8) !void {
    if (std.c.getenv("CUTRANS_PROOF_DIR")) |dir| {
        const path = try T.allocator.print("{s}/{s}.png", .{ std.mem.span(dir), label });
        defer T.allocator.free(path);
        try t.screenshot(path);
    }
}

test "waveform caches only its time range, player, space and revision" {
    var s: Scene = .{};
    // The transport moves the viewport. Drawing no longer pages implicitly.
    s.ruler.settle(s.time);
    defer s.wave.deinit();
    var t: ui.Tester = undefined;
    try t.init(T.allocator, .init(&s, Scene.draw), .{ .width = 660, .height = 360, .scale = 2 });
    defer t.deinit();
    t.advance(1.2);
    if (s.failure) |err| return err;
    try T.expectEqual(41.25, s.session.first);
    try T.expectEqual(40, s.session.reads);
    try T.expect(t.hasText("立体声") and t.hasText("L") and t.hasText("R"));
    try capture(&t, "waveform");
    try s.clickPlot(&t, 0.5);
    try T.expectEqual(1, s.seeks);
    try T.expectEqual(45.0, s.time);
    t.resize(440, 240);
    t.advance(0.25);
    try T.expectEqual(40, s.session.reads);
    s.time = 49.1;
    t.advance(0.25);
    try T.expectEqual(44, s.session.reads);
    s.time = 50.1;
    s.ruler.settle(s.time);
    t.advance(1.2);
    try T.expectEqual(80, s.session.reads);
    s.player = "test.listen";
    t.advance(1.2);
    try T.expectEqual(120, s.session.reads);
    try T.expect(t.hasText("单声道") and !t.hasText("R"));
    s.rev += 1;
    s.session.silence = true;
    t.advance(1.2);
    try T.expectEqual(160, s.session.reads);
    try T.expect(t.hasText("峰值 −∞ dBFS"));
    s.space = "b";
    s.time = -2.0;
    s.ruler.settle(s.time);
    t.advance(1.2);
    try T.expectEqual(200, s.session.reads);
    try s.clickPlot(&t, 0.25);
    try T.expectEqual(-7.5, s.time);
    // Zooming into a cached page can reuse the same quarter-second bins,
    // including a nonintegral left edge, without evaluating another window.
    s.ruler.zoomBy(s.time, false);
    s.ruler.zoomBy(s.time, false);
    s.ruler.zoomBy(s.time, false);
    t.advance(0.3);
    try T.expectEqual(1, s.ruler.span());
    try T.expectEqual(200, s.session.reads);
    try s.clickPlot(&t, 0.5);
    try T.expectApproxEqAbs(s.ruler.first + 0.5, s.time, 1e-6);
    // At the widest zoom keep a compact summary, never full-resolution bins.
    for (0..20) |_| s.ruler.zoomBy(s.time, true);
    t.advance(0.05);
    try T.expectEqual(3600, s.ruler.span());
    try T.expectEqual(1, s.wave.segments[0].lanes[0].len);
    if (s.failure) |err| return err;
}

test "one millisecond across a block boundary and a million second sparse overview" {
    var s: Scene = .{ .time = 0.2499, .ruler = .{ .first = 0.2495, .duration = 0.001 } };
    defer s.wave.deinit();
    var t: ui.Tester = undefined;
    try t.init(T.allocator, .init(&s, Scene.draw), .{ .width = 660, .height = 360, .scale = 2 });
    defer t.deinit();
    t.advance(0.6);
    if (s.failure) |err| return err;
    try capture(&t, "wave-short");
    try T.expectEqual(12000, s.wave.segments[0].lanes[0].len);
    try T.expectEqual(6, s.wave.segments.len);
    try T.expectEqual(2, s.wave.channels);
    try T.expectEqual(6, s.session.reads);
    try s.clickPlot(&t, 0.5);
    try T.expectApproxEqAbs(0.25, s.time, 1e-9);

    // Take at most one chunk per four visible points, plus the cache margin.
    s.time = 0;
    s.ruler.first = -500000.625;
    s.ruler.duration = 1000000;
    t.advance(6);
    if (s.failure) |err| return err;
    try capture(&t, "wave-long");
    try T.expect(t.hasText("稀疏预览"));
    const limit: usize = @intFromFloat(@ceil(s.ruler.monitor.?.w / 4));
    try T.expect(s.wave.segments.len <= limit + 4 and s.wave.step > 1);
    try T.expectEqual(s.wave.segments.len - 4, s.session.reads - 6);
    try s.clickPlot(&t, 0.5);
    try T.expectApproxEqAbs(-0.625, s.time, 1e-8);
    // Silence between samples has not been established even when every
    // inspected chunk is quiet.
    s.session.silence = true;
    s.rev += 1;
    t.advance(6);
    if (s.failure) |err| return err;
    try T.expectEqual(2 * (s.wave.segments.len - 4), s.session.reads - 6);
    try T.expect(t.hasText("稀疏预览") and !t.hasText("峰值 −∞ dBFS"));
}
