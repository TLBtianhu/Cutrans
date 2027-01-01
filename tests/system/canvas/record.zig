//! Record what NanoUI sends to the session. A different observation number
//! on every idle draw makes redundant draws and stale gestures observable.
const std = @import("std");
const host = @import("host");
pub const j = host.j;
pub const merge = host.merge;
pub const monotonicNs = host.monotonicNs;
pub const services = struct {
    pub fn dispatch(session: *Session, a: j.A, args: j.V, _: *?j.S) !j.V {
        if (!j.eq(try j.str(args, "service"), "canvas")) return error.UnexpectedService;
        session.placements += 1;
        if (session.placement) |r| return j.obj(a, .{ .value = try j.obj(a, .{
            .x = j.V{ .float = r[0] },
            .y = j.V{ .float = r[1] },
            .width = j.V{ .float = r[2] },
            .height = j.V{ .float = r[3] },
        }) });
        const area = try j.field(args, "input");
        return j.obj(a, .{ .value = try j.obj(a, .{
            .x = j.int(0),
            .y = j.int(0),
            .width = try j.field(area, "width"),
            .height = try j.field(area, "height"),
        }) });
    }
};
pub const ObservationScheduler = host.ObservationScheduler;
pub const suspension = host.suspension;
pub const demand = host.demand;
pub const media = host.media;
pub const frames_api = host.frames_api;
pub const ReadStamp = host.ReadStamp;

// Keep synchronous calls in flight even when cancelled. The final slot
// exercises the reserved turn for the newest sample in a changing view.
pub const Barrier = struct {
    count: std.atomic.Value(usize) = .init(0),
    started: [3]std.Io.Event = @splat(.unset),
    unblock: [3]std.Io.Event = @splat(.unset),
    finished: [3]std.Io.Event = @splat(.unset),

    pub fn wait(event: *std.Io.Event) !void {
        try event.waitTimeout(std.testing.io, .{ .duration = .{ .clock = .awake, .raw = .fromMilliseconds(3000) } });
    }

    pub fn release(self: *Barrier) void {
        for (&self.unblock) |*event| event.set(std.testing.io);
    }
};

const Gestures = struct {
    active: bool = false,
    cancels: usize = 0,
    actor: j.S = "",
    generation: u64 = 1,

    pub fn editorGeneration(self: *const Gestures, _: j.S, _: j.S, _: j.S, _: i64, _: j.S) u64 {
        return self.generation;
    }

    pub fn cancelClient(self: *Gestures, slot: anytype, actor: j.S) void {
        if (!slot.shared or !j.eq(actor, self.actor)) return;
        self.cancelLocal(slot);
    }

    pub fn cancelLocal(self: *Gestures, slot: anytype) void {
        if (!self.active or !j.eq(slot.space, "s1") or !j.eq(slot.observer, "window-1") or !j.eq(slot.view_id, "left")) return;
        self.active = false;
        self.cancels += 1;
    }

    pub fn boundSettings(_: *Gestures, _: j.A, _: *Session, _: j.S, _: j.S, _: j.S, _: i64, _: j.S) !?j.V {
        return null;
    }
};

const Views = struct {
    generation: u64 = 1,
    position: j.V = j.empty,

    pub fn get(self: *const Views, _: j.S, _: j.S, _: j.S) ?*const Views {
        return self;
    }
};

pub const Session = struct {
    gestures: Gestures = .{},
    views: Views = .{},
    library: struct { changes: u64 = 0 } = .{},
    placements: usize = 0,
    placement: ?[4]f64 = null,
    draws: usize = 0,
    observation: i64 = 0,
    analog: [3]f64 = @splat(0),
    downs: usize = 0,
    field_previews: usize = 0,
    drags: usize = 0,
    ups: usize = 0,
    view_reads: usize = 0,
    modules: struct { diagnostic: j.S = "" } = .{},
    barrier: ?*Barrier = null,

    pub fn organize(_: *Session, _: j.A, _: j.S, _: j.V, _: *?j.S, _: ?*const std.atomic.Value(bool)) anyerror!j.V {
        return error.UnexpectedCall;
    }

    pub fn background(self: *Session, a: j.A, op: j.S, args: j.V, detail: *?j.S, out: ?*media.Raw, _: ?*const std.atomic.Value(bool)) anyerror!j.V {
        if (!j.eq(op, "observe")) return error.UnexpectedCall;
        const gate = self.barrier.?;
        const index = gate.count.fetchAdd(1, .acq_rel);
        defer if (index < gate.started.len) gate.finished[index].set(std.testing.io);
        if (index < gate.started.len) {
            gate.started[index].set(std.testing.io);
            try Barrier.wait(&gate.unblock[index]);
        }
        var local: Session = .{};
        var response = try local.raw(a, args, detail, out.?);
        const stamp = (try j.field(try j.field(args, "request"), "t")).float;
        // Each worker publishes a different label/value at the same hit
        // location. Replacing just the pixels would leave the old hit stale.
        const rev = try j.field(args, "revision");
        var targets = try std.json.Array.initCapacity(a, 1);
        targets.appendAssumeCapacity(try j.obj(a, .{
            .key = j.string("marker"),
            .action = j.string("seek"),
            .x = j.int(0),
            .y = j.int(0),
            .w = j.int(1),
            .h = j.int(1),
            .value = rev,
            .label = j.string(try a.print("r{d}", .{rev.integer})),
        }));
        try response.object.put(a, "targets", .{ .array = targets });
        @constCast(out.?.image.?.rgba)[4] = @intFromFloat(stamp);
        @constCast(out.?.image.?.rgba)[5] = @intCast((try j.field(args, "revision")).integer);
        return response;
    }

    pub fn raw(self: *Session, a: j.A, args: j.V, _: *?j.S, out: *media.Raw) !j.V {
        if (!j.eq(j.str(args, "_client") catch "", self.gestures.actor)) return error.WrongActor;
        const req = try j.field(args, "request");
        const w: u32 = @intCast(try j.id(try j.field(req, "width")));
        const h: u32 = @intCast(try j.id(try j.field(req, "height")));
        const bytes = try a.alloc([4]u8, w * h);
        const editor = j.str(args, "editor") catch "";
        const player = j.str(args, "player") catch "";
        const red: u8 = if (self.gestures.active) 99 else if (editor.len != 0) 77 else if (player.len != 0) 55 else 33;
        @memset(bytes, .{ red, 22, 11, 255 });
        bytes[0] = .{ 240, 100, 21, 128 };
        out.image = .{ .width = w, .height = h, .rgba = std.mem.sliceAsBytes(bytes) };
        self.draws += 1;
        if (!self.gestures.active) self.observation += 1;
        return j.obj(a, .{
            .pointer = j.V{ .bool = j.eq(editor, "demo/main") },
            .observation = j.int(self.observation),
        });
    }

    pub fn call(self: *Session, a: j.A, op: j.S, args: j.V, _: *?j.S) anyerror!j.V {
        if (!j.eq(j.str(args, "_client") catch "", self.gestures.actor)) return error.WrongActor;
        if (j.eq(op, "view")) {
            self.view_reads += 1;
            return j.obj(a, .{ .settings = j.empty });
        }
        if (!j.eq(op, "pointer") or !j.eq(try j.str(args, "space"), "s1") or
            !j.eq(try j.str(args, "observer"), "window-1") or !j.eq(try j.str(args, "viewId"), "left"))
            return error.WrongTarget;
        if (self.observation != (try j.field(args, "observation")).integer) return error.WrongObservation;
        const phase = try j.str(args, "phase");
        if (j.eq(phase, "cancel")) {
            if (!self.gestures.active) return error.NoGesture;
            self.gestures.active = false;
            self.gestures.cancels += 1;
            return j.empty;
        }
        self.analog = .{ (try j.field(args, "x")).float, (try j.field(args, "y")).float, (try j.field(args, "pressure")).float };
        if (j.eq(phase, "down")) {
            if (self.gestures.active) return error.AlreadyPressed;
            self.gestures.active = true;
            self.downs += 1;
        } else if (!self.gestures.active) return error.NoGesture else if (j.eq(phase, "up")) {
            self.gestures.active = false;
            self.ups += 1;
        } else if (j.eq(phase, "drag")) self.drags += 1 else return error.UnknownPhase;
        if (!self.gestures.active) return j.empty;
        const include = j.get(args, "includeValues") orelse j.V{ .bool = false };
        if (!include.bool) return j.obj(a, .{ .preview = j.V{ .bool = true } });
        self.field_previews += 1;
        return j.obj(a, .{ .values = try j.obj(a, .{
            .phase = j.string(try a.dupe(u8, phase)),
            .x = try j.field(args, "x"),
        }) });
    }
};
