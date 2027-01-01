//! One default output per runtime. Only the service thread calls the OS
//! driver. Opening, starting and disposing a unit never own a session lock.
//! A reservation keeps the unit alive. Only a published port consumes PCM.
const std = @import("std");
const audio = @import("../playback/playback.zig");
const native = @import("audio_macos.zig");
const j = @import("../values.zig");
const heap = std.heap.c_allocator;
const Atomic = std.atomic.Value;
const Queue = audio.Queue;
const Frame = audio.Frame;
const Counter = Atomic(u64);
const absent = std.math.maxInt(u64);
pub const max_streams = 64;

const State = enum { closed, opening, starting, running, closing, failed };

pub const Report = struct {
    state: State = .closed,
    generation: u64 = 0,
    creates: u64 = 0,
    starts: u64 = 0,
    closes: u64 = 0,
    streams: u64 = 0,
    callbacks: u64 = 0,
    idleNs: u64 = 5 * std.time.ns_per_s,
    @"error": ?j.S = null,
    statusCode: ?i32 = null,
    requestedNs: ?u64 = null,
    openNs: ?u64 = null,
    createdNs: ?u64 = null,
    initNs: ?u64 = null,
    openedNs: ?u64 = null,
    startNs: ?u64 = null,
    startedNs: ?u64 = null,
    firstCallbackNs: ?u64 = null,
    closedNs: ?u64 = null,

    pub fn json(r: Report, a: j.A) !j.V {
        var result = j.empty;
        inline for (@typeInfo(Report).@"struct".field_names) |name| {
            const v = @field(r, name);
            try result.object.put(a, name, switch (@TypeOf(v)) {
                State => j.string(@tagName(v)),
                u64 => j.int(@intCast(v)),
                ?j.S => if (v) |s| j.string(s) else .null,
                ?i32, ?u64 => if (v) |n| j.int(@intCast(n)) else .null,
                else => unreachable,
            });
        }
        return result;
    }
};

// One serialized render callback per output unit. A single scratch slice
// sized by the driver is reused for each port. Empty and warming callbacks
// output silence and advance no stream clocks.
pub const Mixer = struct {
    io: std.Io,
    requested_ns: u64 = 0,
    scratch: []Frame = &.{},
    ports: [max_streams]Atomic(?*Queue) = @splat(.init(null)),
    epoch: Counter = .init(0),
    callbacks: Counter = .init(0),
    first_ns: Counter = .init(absent),
    callback_error: Atomic(i32) = .init(0),

    pub fn prepare(m: *Mixer, frames: u32) !void {
        if (frames == 0) return error.AudioOutputFormat;
        m.scratch = try heap.alloc(Frame, frames);
        @memset(m.scratch, .{ 0, 0 });
    }

    pub fn reject(m: *Mixer, code: i32) i32 {
        m.callback_error.store(code, .release);
        return code;
    }

    pub fn pull(m: *Mixer, out: []Frame) void {
        _ = m.epoch.fetchAdd(1, .seq_cst);
        defer _ = m.epoch.fetchAdd(1, .seq_cst);
        if (m.first_ns.load(.monotonic) == absent)
            m.first_ns.store(audio.now(m.io) - m.requested_ns, .release);
        _ = m.callbacks.fetchAdd(1, .release);
        @memset(out, .{ 0, 0 });
        const buf = m.scratch[0..out.len];
        for (&m.ports) |*port| {
            const q = port.load(.seq_cst) orelse continue;
            q.pull(buf);
            if (!q.silent) for (out, buf) |*pair, samples| {
                pair[0] += samples[0];
                pair[1] += samples[1];
            };
        }
    }

    // Unpublish before sampling the serial. In the single total order a
    // callback that could have loaded the old pointer has either finished
    // or owns this odd serial. Never wait for a *future* callback.
    fn remove(m: *Mixer, index: usize) bool {
        if (m.ports[index].swap(null, .seq_cst) == null) return false;
        const serial = m.epoch.load(.seq_cst);
        if (serial & 1 != 0) while (m.epoch.load(.seq_cst) == serial) std.atomic.spinLoopHint();
        return true;
    }
};

pub const Driver = struct {
    context: ?*anyopaque = null,
    open: *const fn (*Service) anyerror!*anyopaque,
    start: *const fn (*Service, *anyopaque) anyerror!void,
    close: *const fn (*Service, *anyopaque) void,
};

pub const Service = struct {
    mixer: Mixer,
    driver: Driver,
    thread: std.Thread = undefined,
    mutex: std.Io.Mutex = .init,
    changed: std.Io.Condition = .init,
    report: Report = .{},
    failure: ?anyerror = null,
    quit: bool = false,
    owners: [max_streams]?*Queue = @splat(null),
    users: usize = 0,
    deadline: u64 = 0,

    pub fn create(io: std.Io) !*Service {
        if (@import("builtin").os.tag != .macos) return error.AudioOutputUnavailable;
        return launch(io, .{ .open = native.open, .start = native.start, .close = native.close });
    }

    fn launch(io: std.Io, driver: Driver) !*Service {
        const s = try heap.create(Service);
        errdefer heap.destroy(s);
        s.* = .{ .mixer = .{ .io = io }, .driver = driver };
        s.thread = try std.Thread.spawn(.{}, run, .{s});
        return s;
    }

    pub fn destroy(s: *Service) void {
        const io = s.mixer.io;
        s.mutex.lockUncancelable(io);
        std.debug.assert(s.users == 0);
        s.quit = true;
        s.changed.broadcast(io);
        s.mutex.unlock(io);
        s.thread.join();
        heap.destroy(s);
    }

    pub fn snapshot(s: *Service) Report {
        const io = s.mixer.io;
        s.mutex.lockUncancelable(io);
        defer s.mutex.unlock(io);
        var r = s.report;
        r.callbacks = s.mixer.callbacks.load(.acquire);
        const first = s.mixer.first_ns.load(.acquire);
        if (first != absent) r.firstCallbackNs = first;
        const callback_error = s.mixer.callback_error.load(.acquire);
        if (s.failure) |err| {
            r.@"error" = @errorName(err);
        } else if (callback_error != 0) {
            r.@"error" = @errorName(error.AudioOutputCallback);
            r.statusCode = callback_error;
        }
        return r;
    }

    /// The final desktop report can outlive a short preview. If an OS
    /// start is still in flight, record its real result before exiting.
    /// Never called from stop, ordinary status queries or the event loop.
    pub fn settleStart(s: *Service, generation: u64) void {
        const io = s.mixer.io;
        s.mutex.lockUncancelable(io);
        defer s.mutex.unlock(io);
        while (s.users == 0 and s.report.generation == generation and
            (s.report.state == .starting or s.report.state == .closing))
            s.changed.waitUncancelable(io, &s.mutex);
    }

    // Only the current generation's driver calls these. The worker owns
    // all transitions, including failures that return after a short stop.
    pub fn mark(s: *Service, comptime key: []const u8) void {
        const io = s.mixer.io;
        const time = audio.now(io);
        s.mutex.lockUncancelable(io);
        defer s.mutex.unlock(io);
        @field(s.report, key) = time - s.report.requestedNs.?;
        if (comptime std.mem.eql(u8, key, "createdNs")) s.report.creates += 1;
        if (comptime std.mem.eql(u8, key, "closedNs")) s.report.closes += 1;
    }

    pub fn checked(s: *Service, code: i32, err: anyerror) !void {
        if (code == 0) return;
        s.mutex.lockUncancelable(s.mixer.io);
        s.report.statusCode = code;
        s.mutex.unlock(s.mixer.io);
        return err;
    }

    fn request(s: *Service) bool {
        const io = s.mixer.io;
        const r = &s.report;
        const now = audio.now(io);
        s.deadline = now + r.idleNs;
        defer s.changed.broadcast(io);
        if (r.state != .closed and r.state != .failed) return true;
        s.failure = null;
        s.mixer.requested_ns = now;
        s.mixer.first_ns.store(absent, .release);
        s.mixer.callback_error.store(0, .release);
        r.* = .{
            .state = .opening,
            .generation = r.generation + 1,
            .creates = r.creates,
            .starts = r.starts,
            .closes = r.closes,
            .idleNs = r.idleNs,
            .requestedNs = now,
        };
        return false;
    }

    pub fn prewarm(s: *Service) void {
        const io = s.mixer.io;
        s.mutex.lockUncancelable(io);
        defer s.mutex.unlock(io);
        if (s.users == 0 and s.report.state != .closing) _ = s.request();
    }

    pub fn trim(s: *Service) bool {
        const io = s.mixer.io;
        s.mutex.lockUncancelable(io);
        defer s.mutex.unlock(io);
        if (s.users != 0 or s.deadline == 0) return false;
        switch (s.report.state) {
            .opening, .starting, .running => {
                s.deadline = 0;
                s.changed.broadcast(io);
                return true;
            },
            else => return false,
        }
    }

    pub fn reserve(s: *Service, q: *Queue) !void {
        const io = s.mixer.io;
        s.mutex.lockUncancelable(io);
        defer s.mutex.unlock(io);
        while (s.report.state == .closing and !q.halted.load(.acquire))
            s.changed.waitUncancelable(io, &s.mutex);
        if (q.halted.load(.acquire)) return;
        if (s.users != 0) if (s.failure) |err| return err;
        if (std.mem.findScalar(?*Queue, &s.owners, q) != null) return error.PlaybackExists;
        const slot = std.mem.findScalar(?*Queue, &s.owners, null) orelse return error.TooManyPlaybacks;
        const reused = s.request();
        s.owners[slot] = q;
        s.users += 1;
        q.device_reused.store(reused, .release);
        q.startup.device_generation.store(s.report.generation, .release);
    }

    pub fn wait(s: *Service, q: *Queue) !void {
        const io = s.mixer.io;
        s.mutex.lockUncancelable(io);
        defer s.mutex.unlock(io);
        while (!q.halted.load(.acquire)) {
            if (s.failure) |err| return err;
            if (s.report.state == .running) return;
            s.changed.waitUncancelable(io, &s.mutex);
        }
    }

    pub fn attach(s: *Service, q: *Queue) void {
        const io = s.mixer.io;
        s.mutex.lockUncancelable(io);
        defer s.mutex.unlock(io);
        if (q.halted.load(.acquire)) return;
        const i = std.mem.findScalar(?*Queue, &s.owners, q).?;
        std.debug.assert(s.report.state == .running and s.mixer.ports[i].load(.acquire) == null);
        q.mark(&q.startup.device_attached_ns);
        s.mixer.ports[i].store(q, .seq_cst);
        s.report.streams += 1;
    }

    // Stop and producer exit can race. Only the first unregisters. Holding
    // the control mutex through the grace period keeps both from freeing q.
    pub fn detach(s: *Service, q: *Queue) void {
        const io = s.mixer.io;
        s.mutex.lockUncancelable(io);
        defer s.mutex.unlock(io);
        const i = std.mem.findScalar(?*Queue, &s.owners, q) orelse return;
        if (s.mixer.remove(i)) s.report.streams -= 1;
        s.owners[i] = null;
        s.users -= 1;
        if (s.users == 0) s.deadline = audio.now(io) + s.report.idleNs;
        s.changed.broadcast(io);
    }

    // Called only by run, entered and returned with the control mutex held.
    fn close(s: *Service, unit: *anyopaque) void {
        const io = s.mixer.io;
        s.report.state = .closing;
        s.mutex.unlock(io);
        s.driver.close(s, unit);
        s.mark("closedNs");
        s.mutex.lockUncancelable(io);
    }

    fn activate(s: *Service) !?*anyopaque {
        const io = s.mixer.io;
        s.report.openNs = audio.now(io) - s.report.requestedNs.?;
        s.mutex.unlock(io);
        const unit = s.driver.open(s) catch |err| {
            s.mutex.lockUncancelable(io);
            return err;
        };
        s.mutex.lockUncancelable(io);
        s.report.openedNs = audio.now(io) - s.report.requestedNs.?;
        if (s.quit or (s.users == 0 and s.deadline == 0)) {
            s.close(unit);
            return null;
        }
        s.report.state = .starting;
        s.report.startNs = audio.now(io) - s.report.requestedNs.?;
        s.mutex.unlock(io);
        s.driver.start(s, unit) catch |err| {
            s.mutex.lockUncancelable(io);
            s.close(unit);
            return err;
        };
        s.mutex.lockUncancelable(io);
        s.report.startedNs = audio.now(io) - s.report.requestedNs.?;
        s.report.starts += 1;
        return unit;
    }

    fn run(s: *Service) void {
        const io = s.mixer.io;
        s.mutex.lockUncancelable(io);
        defer s.mutex.unlock(io);
        while (true) {
            while (!s.quit and s.report.state != .opening)
                s.changed.waitUncancelable(io, &s.mutex);
            if (s.quit) return;
            defer {
                heap.free(s.mixer.scratch);
                s.mixer.scratch = &.{};
                s.report.state = if (s.failure == null) .closed else .failed;
                s.changed.broadcast(io);
            }
            const unit = s.activate() catch |err| {
                s.failure = err;
                continue;
            } orelse continue;
            s.report.state = .running;
            s.changed.broadcast(io);
            while (!s.quit) {
                if (s.users != 0) {
                    s.changed.waitUncancelable(io, &s.mutex);
                } else {
                    const delay = s.deadline -| audio.now(io);
                    if (delay == 0) break;
                    s.changed.waitTimeout(io, &s.mutex, .{ .duration = .{
                        .clock = .awake,
                        .raw = .fromNanoseconds(@intCast(delay)),
                    } }) catch {};
                }
            }
            s.close(unit);
        }
    }
};

const TestDriver = struct {
    starting: std.Io.Event = .unset,
    allow: std.Io.Event = .unset,
    closes: usize = 0,
    fail: bool = false,

    fn launch(self: *TestDriver) !*Service {
        return Service.launch(std.testing.io, .{ .context = self, .open = open, .start = start, .close = close });
    }

    fn open(s: *Service) !*anyopaque {
        try s.mixer.prepare(512);
        s.mark("createdNs");
        s.mark("initNs");
        return s.driver.context.?;
    }

    fn start(s: *Service, ctx: *anyopaque) !void {
        const self: *TestDriver = @ptrCast(@alignCast(ctx));
        self.starting.set(s.mixer.io);
        try self.allow.waitTimeout(s.mixer.io, .{ .duration = .{ .clock = .awake, .raw = .fromSeconds(3) } });
        if (self.fail) return s.checked(-50, error.AudioOutputStart);
        // A real render callback can occur before the OS start returns.
        var buf: [256]Frame = undefined;
        s.mixer.pull(&buf);
        for (buf) |pair| try std.testing.expectEqual(Frame{ 0, 0 }, pair);
    }

    fn close(_: *Service, ctx: *anyopaque) void {
        const self: *TestDriver = @ptrCast(@alignCast(ctx));
        self.closes += 1;
    }

    fn awaitState(s: *Service, state: State) !Report {
        const end = audio.now(s.mixer.io) + 3 * std.time.ns_per_s;
        while (audio.now(s.mixer.io) < end) {
            const r = s.snapshot();
            if (r.state == state) return r;
            try std.Io.sleep(s.mixer.io, .fromMilliseconds(1), .awake);
        }
        return error.Timeout;
    }

    fn enqueue(q: *Queue, at: i64, pair: Frame) void {
        q.block(0).* = .{ .first = at, .valid_from = 0, .seek = 0, .blend_frames = 0, .samples = @splat(pair) };
        q.position.store(at, .release);
        q.tail.publish();
    }
};

test "shared output prewarms without a queue, mixes per stream and closes after idle" {
    const t = std.testing;
    var driver: TestDriver = .{};
    const s = try driver.launch();
    defer s.destroy();
    defer driver.allow.set(t.io);
    s.prewarm();
    try driver.starting.waitTimeout(t.io, .{ .duration = .{ .clock = .awake, .raw = .fromSeconds(3) } });
    try t.expectEqual(.starting, s.snapshot().state);

    var left: Queue = .{ .io = t.io, .started_ns = audio.now(t.io), .meter = true };
    var right: Queue = .{ .io = t.io, .started_ns = audio.now(t.io), .meter = true };
    var silent: Queue = .{ .io = t.io, .started_ns = audio.now(t.io), .meter = true, .silent = true };
    try s.reserve(&left);
    defer s.detach(&left);
    try t.expectError(error.PlaybackExists, s.reserve(&left));
    try t.expect(!s.trim());
    driver.allow.set(t.io);
    try s.wait(&left);
    try t.expect(left.device_reused.load(.acquire));
    try t.expectEqual(@as(u64, 0), left.report.callbacks);
    const early = s.snapshot();
    try t.expect(early.firstCallbackNs.? <= early.startedNs.?);
    try t.expectEqual(1, early.callbacks);
    try t.expectEqual(0, early.streams);
    try s.reserve(&right);
    defer s.detach(&right);
    try s.reserve(&silent);
    defer s.detach(&silent);
    TestDriver.enqueue(&left, -300, .{ 0.125, -0.5 });
    TestDriver.enqueue(&right, 1200, .{ 0.25, 0.5 });
    TestDriver.enqueue(&silent, 0, .{ 0.875, 1 });
    s.attach(&left);
    s.attach(&right);
    s.attach(&silent);
    var out: [256]Frame = undefined;
    s.mixer.pull(&out);
    for (out) |pair| try t.expectEqual(Frame{ 0.375, 0 }, pair);
    try t.expectEqual(-44, left.report.content_frame);
    try t.expectEqual(1456, right.report.content_frame);
    try t.expectEqual(256, silent.report.content_frame);
    try t.expectEqual(1, silent.report.peak);
    try t.expectEqual(3, s.snapshot().streams);
    try t.expectEqual(1, s.snapshot().creates);
    try t.expectEqual(1, s.snapshot().starts);
    s.detach(&left);
    s.detach(&silent);
    s.mixer.pull(&out);
    for (out) |pair| try t.expectEqual(Frame{ 0.25, 0.5 }, pair);
    try t.expectEqual(1, left.report.callbacks);
    try t.expectEqual(2, right.report.callbacks);
    try t.expectEqual(1, silent.report.callbacks);
    s.detach(&right);
    try t.expect(s.trim());
    const done = try TestDriver.awaitState(s, .closed);
    try t.expectEqual(1, done.closes);
    try t.expectEqual(3, done.callbacks);
    try t.expect(done.closedNs.? >= early.startedNs.?);
}

test "shared output records a late start error after stop and retries on demand" {
    const t = std.testing;
    var driver: TestDriver = .{ .fail = true };
    const s = try driver.launch();
    defer s.destroy();
    defer driver.allow.set(t.io);
    var first: Queue = .{ .io = t.io, .started_ns = audio.now(t.io) };
    try s.reserve(&first);
    defer s.detach(&first);
    try driver.starting.waitTimeout(t.io, .{ .duration = .{ .clock = .awake, .raw = .fromSeconds(3) } });
    first.halted.store(true, .release);
    s.detach(&first);
    driver.allow.set(t.io);
    s.settleStart(1);
    const failed = s.snapshot();
    try t.expectEqual(.failed, failed.state);
    try t.expectEqualStrings("AudioOutputStart", failed.@"error".?);
    try t.expectEqual(-50, failed.statusCode.?);
    try t.expect(failed.startedNs == null and failed.startNs != null);
    try t.expectEqual(1, failed.closes);
    try t.expectEqual(0, failed.callbacks);
    try t.expectEqual(0, first.report.callbacks);
    driver.fail = false;
    s.mutex.lockUncancelable(t.io);
    s.report.idleNs = 10 * std.time.ns_per_ms;
    s.mutex.unlock(t.io);
    var retry: Queue = .{ .io = t.io, .started_ns = audio.now(t.io) };
    try s.reserve(&retry);
    defer s.detach(&retry);
    try s.wait(&retry);
    try t.expect(!retry.device_reused.load(.acquire));
    try t.expectEqual(2, retry.startup.device_generation.load(.acquire));
    const stopped = audio.now(t.io);
    s.detach(&retry);
    const done = try TestDriver.awaitState(s, .closed);
    try t.expect(done.requestedNs.? + done.closedNs.? >= stopped + done.idleNs);
    try t.expect(done.@"error" == null and done.statusCode == null);
    try t.expectEqual(2, done.creates);
    try t.expectEqual(1, done.starts);
    try t.expectEqual(2, done.closes);
}

test "shared output unpublishes before waiting for the last reader" {
    const t = std.testing;
    const Removal = struct {
        done: Atomic(bool) = .init(false),

        fn run(self: *@This(), m: *Mixer) void {
            self.done.store(m.remove(0), .release);
        }
    };
    var m: Mixer = .{ .io = t.io };
    var q: Queue = .{ .io = t.io, .started_ns = audio.now(t.io) };
    m.ports[0].store(&q, .seq_cst);
    var removal: Removal = .{};
    // Hold the reader after it has taken the old pointer. A later reader
    // can already see the empty slot but the queue must remain alive.
    _ = m.epoch.fetchAdd(1, .seq_cst);
    try t.expect(m.ports[0].load(.seq_cst) == &q);
    {
        const thread = try std.Thread.spawn(.{}, Removal.run, .{ &removal, &m });
        defer thread.join();
        defer _ = m.epoch.fetchAdd(1, .seq_cst);
        const end = audio.now(t.io) + 3 * std.time.ns_per_s;
        while (m.ports[0].load(.seq_cst) != null) {
            if (audio.now(t.io) >= end) return error.Timeout;
            try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
        }
        try t.expect(!removal.done.load(.acquire));
    }
    try t.expect(removal.done.load(.acquire));
    try t.expect(!m.remove(0));
}

test "shared output joins the idle driver on shutdown and reports rejected buffers" {
    const t = std.testing;
    var driver: TestDriver = .{};
    driver.allow.set(t.io);
    {
        const s = try driver.launch();
        defer s.destroy();
        s.prewarm();
        const running = try TestDriver.awaitState(s, .running);
        try t.expectEqual(0, running.streams);
        _ = s.mixer.reject(-10874);
        const failed = s.snapshot();
        try t.expectEqualStrings("AudioOutputCallback", failed.@"error".?);
        try t.expectEqual(-10874, failed.statusCode.?);
        try t.expectEqual(1, failed.callbacks);
    }
    try t.expectEqual(1, driver.closes);
}
