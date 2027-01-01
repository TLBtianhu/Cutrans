//! A view can disappear while its plugin is still computing. Only the GUI
//! owns the handle. The workers own requests and never retain a Desk, Canvas,
//! NanoUI context, view string, or frame allocator.
//!
//! A Lane owns one subscription. Superseding that subscription does not
//! wait for a producer to drain, or discard other subscribers' work.
const std = @import("std");
const host = @import("session");
const ui = @import("nanoui").ui;
const j = host.j;
const heap = std.heap.c_allocator;
const Stream = if (@hasDecl(host, "frame_stream")) host.frame_stream.Stream else void;

// Installed once on the thread running the app's event loop. Unit embedders
// without a scheduler may drain the very same requests inline.
threadlocal var scheduler: ?*Pool = null;
threadlocal var published = false;

pub fn takePublished() bool {
    const value = published;
    published = false;
    return value;
}

pub const bgra = @import("display_bgra.zig").convert;

/// Borrow the completed surface until NanoUI has drawn this frame. No
/// conversion, GPU readback or pixel allocation takes place on the UI thread.
pub fn texture(image: host.media.Image) ui.Texture {
    if (image.texture) |gpu| if (gpu.displayHandle("ct.metal.display")) |handle| return .{
        .width = image.width,
        .height = image.height,
        .mtl_texture = handle,
        .encoding = .display_sdr,
        .tone_map = false,
    };
    return .{ .width = image.width, .height = image.height, .bgra = image.display() };
}

const Workers = host.ObservationScheduler(host);
pub const Request = Workers.Request;

/// Only the event loop holds a mounted subscription. The shared scheduler
/// never refers to a window, GUI state or per-frame allocator.
pub const Pool = struct {
    core: Workers.Pool,
    capture: bool,
    waiting: bool = false,
    next_channel: u64 = 0,

    pub fn start(self: *Pool, io: std.Io, capture: bool) !void {
        std.debug.assert(scheduler == null);
        self.* = .{ .core = undefined, .capture = capture };
        try self.core.start(io);
        scheduler = self;
    }

    pub fn stop(self: *Pool) void {
        scheduler = null;
        self.core.stop();
    }
};

// NanoUI's offscreen clock can advance two virtual seconds in <1 ms. Give
// background calls a scheduling turn between simulated frames, after all
// borrowed layout data is released. Never sleep in a live window or on a lock.
pub fn afterView() void {
    const pool = scheduler orelse return;
    if (pool.capture and pool.waiting) std.Io.sleep(pool.core.io, .fromMilliseconds(1), .awake) catch {};
    pool.waiting = false;
}

pub fn retire(stream: *Stream) void {
    if (stream.worker == null) return;
    const pool = scheduler orelse return stream.deinit();
    stream.cancel();
    const task = heap.create(Request) catch return stream.deinit();
    task.* = .{ .retired = stream.* };
    stream.* = .{};
    _ = pool.core.submit(task) catch unreachable;
}

pub const Lane = struct {
    task: ?*Request = null,
    channel: u64 = 0,
    seek: u64 = 0,
    mode: host.demand.Mode = .exact,
    retry: bool = false,

    pub fn cancel(self: *Lane) void {
        self.retry = false;
        const task = self.task orelse return;
        if (scheduler) |pool| pool.core.forget(task) else task.cancelled.store(true, .release);
        task.release();
        self.task = null;
    }

    fn compatible(self: *Lane, a: j.A, args: j.V, mode: host.demand.Mode, seek: u64) !bool {
        if (self.seek != seek or self.mode != mode) return false;
        const previous = self.task.?.args;
        const issued = host.demand.Request.init(previous, mode);
        const wanted = host.demand.Request.init(args, mode);
        if (issued.sameSample(wanted)) return true;
        // A slow continuous observer may trail the clock within this run.
        // Ignore *only* forward time. A resize, signal or scale change must
        // still agree exactly, even if the clock advanced at the same time.
        if (mode != .continuous or !issued.sameSource(wanted)) return false;
        const before = j.get(try j.field(previous, "request"), "t") orelse return false;
        var request = try j.copy(a, try j.field(args, "request"));
        const after = j.get(request, "t") orelse return false;
        if (!mode.accepts(after.float, before.float, 1)) return false;
        try request.object.put(a, "t", before);
        var aligned = try j.copy(a, args);
        try aligned.object.put(a, "request", request);
        return issued.sameSample(host.demand.Request.init(aligned, mode));
    }

    const Decision = enum { keep, replace, retry_unknown };

    // Called under the session gate, never under the worker-pool mutex.
    // A completion may sit in the GUI mailbox across several more edits.
    // Recheck it against the same live inputs as a parked observation.
    fn revision(self: *Lane, task: *Request, args: j.V) Decision {
        const target = j.get(args, "revision") orelse return .keep;
        const from = j.get(task.args, "revision") orelse return .replace;
        const ready = task.ready.load(.acquire);
        if (ready and task.obsolete()) return .replace;
        const checked = if (ready) (if (task.result) |result| j.get(result, "checkedRevision") orelse from else |_| from) else from;
        if (@hasField(host.Session, "spaces")) {
            const space = task.session.spaces.get((j.get(args, "space") orelse return .replace).string) orelse return .replace;
            // An inspector can briefly leave the gate while laying out a
            // pinned revision. Another writer may already have advanced it.
            const current = space.borrow().value;
            if (checked.integer == target.integer and checked.integer == current.object.get("revision").?.integer) return .keep;
            switch (task.stamp.check(current, &space.modules)) {
                .valid => return .keep,
                .stale => return .replace,
                .unknown => {},
            }
        } else if (checked.integer == target.integer) return .keep;
        // A synchronous call can be between reads. Give a newer revision
        // one chance to bypass it, then let the replacement finish its
        // input checks. Repeated unrelated writes cannot starve the view.
        if (ready or !task.started.load(.acquire)) return .replace;
        return if (self.retry) .keep else .retry_unknown;
    }

    pub fn observe(self: *Lane, c: *ui.Context, session: *host.Session, args: j.V, mode: host.demand.Mode, seek: u64) !?*Request {
        var verified = false;
        if (self.task) |task| {
            verified = task.ready.load(.acquire);
            const decision = if (try self.compatible(c.alloc(), args, mode, seek)) self.revision(task, args) else Decision.replace;
            if (decision != .keep) {
                self.cancel();
                self.retry = decision == .retry_unknown;
                verified = false;
            }
        }
        if (self.task == null) {
            self.mode = mode;
            self.seek = seek;
            if (self.channel == 0) if (scheduler) |pool| {
                pool.next_channel += 1; // Written only by the UI thread.
                self.channel = pool.next_channel;
            };
            try self.enqueue(session, "observe", args, true, self.channel, null);
        }
        const task = self.poll(c) orelse return null;
        self.retry = false;
        // Recheck if the worker completed between the probes above. Once
        // ready, the result and its evidence stay immutable during adoption.
        if (task.obsolete() or (!verified and self.revision(task, args) != .keep)) {
            task.release();
            c.animationFrame();
            return null;
        }
        return task;
    }

    // Commands and exact reads never participate in replacement.
    pub fn submit(self: *Lane, session: *host.Session, op: j.S, args: j.V, native: bool) !void {
        try self.enqueue(session, op, args, native, 0, null);
    }

    pub fn submitPrepared(self: *Lane, session: *host.Session, op: j.S, args: j.V, prepare: Request.Prepare) !void {
        try self.enqueue(session, op, args, true, 0, prepare);
    }

    /// All request fields are immutable from this point until release.
    fn enqueue(self: *Lane, session: *host.Session, op: j.S, args: j.V, native: bool, channel: u64, prepare: ?Request.Prepare) !void {
        std.debug.assert(self.task == null);
        const task = try heap.create(Request);
        task.* = .{ .session = session, .native = native, .channel = channel, .convert = bgra };
        task.prepare_output = prepare;
        errdefer task.release();
        const a = task.arena.allocator();
        task.op = try a.dupe(u8, op);
        task.args = try j.clone(a, args);
        if (scheduler) |pool| {
            if (native and j.eq(op, "observe")) task.raw.stamp = &task.stamp;
            try task.identify();
            task.refs.store(2, .monotonic);
            const shared = pool.core.submit(task) catch |err| {
                task.refs.store(1, .monotonic);
                return err;
            };
            if (shared != task) {
                task.refs.store(1, .monotonic);
                task.release();
                self.task = shared;
                return;
            }
        } else {
            task.result = if (native and @hasDecl(host.Session, "rawOperation"))
                session.rawOperation(a, op, task.args, &task.detail, &task.raw)
            else if (native or !@hasDecl(host.Session, "call"))
                session.raw(a, task.args, &task.detail, &task.raw)
            else if (@hasField(host.Session, "jobs") and j.eq(op, "job.snapshot"))
                session.jobs.preview(session, a, try j.str(task.args, "space"), try j.str(task.args, "job"), &task.detail)
            else
                session.call(a, op, task.args, &task.detail);
            task.finish();
        }
        self.task = task;
    }

    pub fn poll(self: *Lane, c: *ui.Context) ?*Request {
        const task = self.task orelse return null;
        if (!task.ready.load(.acquire)) {
            if (scheduler) |pool| pool.waiting = true;
            c.animationFrame();
            return null;
        }
        self.task = null;
        if (j.eq(task.op, "patch") or j.eq(task.op, "action") or j.eq(task.op, "job.commit") or
            (j.eq(task.op, "transaction") and !(j.get(task.args, "preview") orelse j.V{ .bool = false }).bool) or
            j.eq(task.op, "write") or j.eq(task.op, "create") or j.eq(task.op, "delete") or j.eq(task.op, "organize.copy") or
            (j.eq(task.op, "pointer") and j.eq(j.str(task.args, "phase") catch "", "up"))) published = true;
        return task;
    }
};

/// Retain a textual value for one stage. The last completed clock sample is
/// useful during playback only. A seek, new target or revision invalidates it.
pub const Value = struct {
    heap_owner: std.heap.ArenaAllocator = .init(std.heap.page_allocator),
    painted: ?j.V = null,
    shown_seek: u64 = 0,
    text: j.S = "",
    lane: Lane = .{},

    pub fn deinit(self: *Value) void {
        self.lane.cancel();
        self.heap_owner.deinit();
        self.* = .{};
    }

    fn time(args: j.V) f64 {
        return if (j.get(args.object.get("request").?, "t")) |v| v.float else 0;
    }

    fn matches(prev: j.V, next: j.V, playing: bool) bool {
        return j.eq(prev.object.get("space").?.string, next.object.get("space").?.string) and
            prev.object.get("id").?.integer == next.object.get("id").?.integer and
            prev.object.get("revision").?.integer == next.object.get("revision").?.integer and
            j.eq(j.str(prev, "player") catch "", j.str(next, "player") catch "") and
            (time(prev) == time(next) or (playing and time(prev) < time(next)));
    }

    pub fn lines(self: *Value, c: *ui.Context, session: *host.Session, args: j.V, playing: bool, seek: u64) !j.S {
        if (self.painted) |old| {
            if (matches(old, args, false) and self.shown_seek == seek) {
                self.lane.cancel();
                return self.text;
            }
        }
        if (try self.lane.observe(c, session, args, if (playing) .continuous else .latest, seek)) |sample| {
            defer sample.release();
            const result = try sample.result;
            self.painted = null;
            self.text = "";
            _ = self.heap_owner.reset(.retain_capacity);
            const a = self.heap_owner.allocator();
            self.text = try std.json.Stringify.valueAlloc(a, j.get(result, "value") orelse result, .{ .whitespace = .indent_2 });
            self.painted = try j.clone(a, sample.args);
            self.shown_seek = seek;
            self.painted.?.object.getPtr("revision").?.* = try j.field(args, "revision");
            return self.text;
        }
        if (self.painted) |old| if (self.shown_seek == seek and matches(old, args, playing)) return self.text;
        return "正在计算…";
    }
};
