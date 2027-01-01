//! Commands and publication happen on the session owner. Workers never inspect
//! this table or borrow a request arena. An observer is just a handle by name.
const std = @import("std");
const j = @import("../values.zig");
const audio = @import("playback.zig");
const output = @import("../platform/audio_output.zig");
const monitor = @import("../views/monitor.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const heap = std.heap.c_allocator;

/// A view is a source only when the caller explicitly requests monitoring.
/// The producer sees a detached settings value, never a key into live UI state.
pub const Source = struct {
    editor: S,
    observer: S,
    view_id: S,

    fn parse(args: V) !?Source {
        if (j.get(args, "editor") == null and j.get(args, "observer") == null and j.get(args, "viewId") == null) return null;
        if (j.get(args, "player") != null) return error.AmbiguousPlaybackSource;
        return .{ .editor = try j.str(args, "editor"), .observer = try j.str(args, "observer"), .view_id = try j.str(args, "viewId") };
    }
    fn snapshot(src: Source, host: anytype, a: A, s: *Stream) !audio.Monitor {
        return .{ .editor = src.editor, .view = try monitor.resolve(host, a, s.space, s.id, src.editor, src.observer, src.view_id) };
    }
    fn stamp(src: Source, host: anytype, s: *Stream) !monitor.Stamp {
        return monitor.stamp(host, s.space, s.id, src.editor, src.observer, src.view_id);
    }
};

const Listening = struct {
    source: Source,
    stamp: monitor.Stamp,
    serial: u64 = 1,

    fn init(src: Source, mark: monitor.Stamp) !Listening {
        const observer = try heap.dupe(u8, src.observer);
        errdefer heap.free(observer);
        const view_id = try heap.dupe(u8, src.view_id);
        errdefer heap.free(view_id);
        return .{ .source = .{ .editor = try heap.dupe(u8, src.editor), .observer = observer, .view_id = view_id }, .stamp = mark };
    }
    fn deinit(self: Listening) void {
        heap.free(self.source.observer);
        heap.free(self.source.view_id);
        heap.free(self.source.editor);
    }
};

pub const Stream = struct {
    name: S,
    space: S,
    id: i64,
    sound: audio.Playback = .{},
    observed_revision: i64,
    failure: ?anyerror = null,
    generation: u64,
    viewers: usize = 0,
    followers: usize = 0,
    listening: ?Listening = null,
    preview: bool = false,

    // The producer already closes the port at the content boundary, even
    // without commands. Reclaim the remaining queue and graph on the owner
    // thread, keeping just the source identity and final receipt.
    fn collect(s: *Stream) bool {
        if (!s.sound.completed()) return false;
        s.sound.stop();
        return true;
    }

    fn invalidate(s: *Stream, err: anyerror) void {
        s.sound.stop();
        // The last callback may have completed during source validation.
        if (!s.sound.completed()) s.failure = err;
    }

    fn release(stream: *Stream) void {
        stream.sound.deinit();
        if (stream.listening) |link| link.deinit();
        heap.free(stream.name);
        heap.destroy(stream);
    }
    fn describe(stream: *Stream, a: A) !V {
        var result = try stream.sound.status(a);
        try result.object.put(a, "session", j.string(try a.dupe(u8, stream.name)));
        try result.object.put(a, "space", j.string(stream.space));
        try result.object.put(a, "id", j.int(stream.id));
        try result.object.put(a, "viewers", j.int(@intCast(stream.viewers)));
        try result.object.put(a, "followers", j.int(@intCast(stream.followers)));
        if (stream.listening) |link| {
            try result.object.put(a, "monitor", try j.obj(a, .{
                .editor = j.string(try a.dupe(u8, link.source.editor)),
                .observer = j.string(try a.dupe(u8, link.source.observer)),
                .viewId = j.string(try a.dupe(u8, link.source.view_id)),
                .generation = j.int(@intCast(link.serial)),
            }));
        }
        try result.object.put(a, "preview", .{ .bool = stream.preview });
        try result.object.put(a, "observedRevision", j.int(stream.observed_revision));
        if (stream.failure) |err| {
            try result.object.put(a, "phase", j.string("failed"));
            try result.object.put(a, "error", j.string(@errorName(err)));
        }
        return result;
    }

    fn refresh(s: *Stream, host: anytype, rev: i64) !void {
        if (s.listening) |*link| {
            const mark = try link.source.stamp(host, s);
            if (mark.identity != link.stamp.identity or !std.mem.eql(u8, &mark.provider, &link.stamp.provider))
                return error.MonitorSourceChanged;
            const changed = !std.meta.eql(mark, link.stamp);
            if (!changed and rev == s.observed_revision) return;
            var temp = std.heap.ArenaAllocator.init(heap);
            defer temp.deinit();
            const previous = s.sound.monitor;
            try s.sound.updateWithMonitor(host, try link.source.snapshot(host, temp.allocator(), s));
            if (previous != s.sound.monitor) link.serial += 1;
            link.stamp = mark;
        } else {
            if (rev == s.observed_revision) return;
            try s.sound.update(host);
        }
        s.observed_revision = rev;
    }
};

pub const Hub = struct {
    streams: std.StringArrayHashMapUnmanaged(*Stream) = .empty,
    producers: audio.Producers = .{},
    device: ?*output.Service = null,
    serial: u64 = 0,
    mute_output: bool = false,
    listener: ?struct { ctx: *anyopaque, finished: *const fn (*anyopaque, *const Stream) void } = null,
    pub fn deinit(self: *Hub) void {
        for (self.streams.values()) |s| s.release();
        self.streams.deinit(heap);
        self.producers.drain();
        if (self.device) |d| d.destroy();
    }

    // Allocate only for an explicit sound source. The runtime owns the
    // service for all spaces, including draft previews outside streams.
    pub fn outputDevice(self: *Hub, io: std.Io) !*output.Service {
        if (self.device == null) self.device = try output.Service.create(io);
        return self.device.?;
    }

    pub fn prewarmDevice(self: *Hub, io: std.Io) void {
        const d = self.outputDevice(io) catch return;
        d.prewarm();
    }

    pub fn trimDevice(self: *Hub) bool {
        return if (self.device) |d| d.trim() else false;
    }

    pub fn deviceReport(self: *Hub, a: A) !V {
        const report = if (self.device) |d| d.snapshot() else output.Report{};
        return report.json(a);
    }

    pub fn find(self: *Hub, name: S) ?*Stream {
        return self.streams.get(name);
    }
    pub fn remove(self: *Hub, name: S) void {
        if (self.streams.fetchSwapRemove(name)) |item| {
            item.value.sound.stop();
            if (self.listener) |l| l.finished(l.ctx, item.value);
            item.value.release();
        }
    }
    pub fn close(self: *Hub, space: S) void {
        var n = self.streams.count();
        while (n > 0) {
            n -= 1;
            const s = self.streams.values()[n];
            if (j.eq(space, s.space)) self.remove(s.name);
        }
    }

    // Installation can complete outside a command. The editor and its
    // libraries are intentionally absent from the work's package pins.
    // Inspect their closure only on replacement, never on a device callback.
    pub fn replaced(self: *Hub, space: S, modules: anytype, name: S) void {
        for (self.streams.values()) |s| {
            if (s.failure != null or !j.eq(s.space, space) or s.collect()) continue;
            const link = s.listening orelse continue;
            const pkg = std.mem.sliceTo(link.source.editor, '/');
            var temp = std.heap.ArenaAllocator.init(heap);
            defer temp.deinit();
            var pins = j.empty;
            modules.include(temp.allocator(), &pins, pkg, 0) catch |err| {
                s.invalidate(err);
                continue;
            };
            if (j.get(pins, name) != null) s.invalidate(error.MonitorSourceChanged);
        }
    }

    /// Invoked once a transaction has committed, including jobs and direct CUT
    /// edits. Never let a rendering error change the outcome of a transaction.
    pub fn publish(self: *Hub, host: anytype) void {
        for (self.streams.values()) |s| {
            if (s.failure != null or s.collect()) continue;
            const owner = host.spaces.get(s.space) orelse continue;
            const rev = (j.get(owner.store.current(), "revision") orelse continue).integer;
            s.refresh(host, rev) catch |err| s.invalidate(err);
        }
    }

    pub const Options = struct {
        player: ?S = null,
        source: ?Source = null,
        silence: bool,
        async_start: bool,
        length_frames: ?u32 = null,
    };

    pub fn start(self: *Hub, host: anytype, a: A, name: S, space: S, id: i64, t: f64, options: Options) !*Stream {
        const e = host.spaces.getEntry(space) orelse return error.MissingSpace;
        if (name.len == 0 or name.len > 256) return error.InvalidPlaybackName;
        if (self.find(name) != null) return error.PlaybackExists;
        for (self.streams.values()) |other| _ = other.collect();
        const rev = (try j.field(e.value_ptr.*.store.current(), "revision")).integer;
        const key = try heap.dupe(u8, name);
        errdefer heap.free(key);
        const s = try heap.create(Stream);
        errdefer heap.destroy(s);
        self.serial += 1;
        s.* = .{ .generation = self.serial, .name = key, .space = e.key_ptr.*, .id = id, .observed_revision = rev };
        s.sound.silent = options.silence or self.mute_output;
        s.sound.meter = true;
        s.sound.async_start = options.async_start;
        s.sound.length_frames = options.length_frames;
        if (options.source) |src| s.listening = try Listening.init(src, try src.stamp(host, s));
        errdefer if (s.listening) |link| link.deinit();
        errdefer s.sound.deinit();
        try s.sound.startWithMonitor(host, a, s.space, id, rev, t, options.player, if (options.source) |src| try src.snapshot(host, a, s) else null);
        try self.streams.put(heap, key, s);
        return s;
    }

    fn seconds(args: V) !f64 {
        const t: f64 = switch (try j.field(args, "t")) {
            .integer => |n| @floatFromInt(n),
            .float => |f| f,
            else => return error.InvalidTime,
        };
        if (!std.math.isFinite(t) or @abs(t) > 1e9) return error.InvalidTime;
        return t;
    }
    pub fn call(self: *Hub, host: anytype, a: A, op: S, args: V) !V {
        return self.route(host, a, op, args, null);
    }

    /// The desktop owns the gate on entry and on return. Rendering the
    /// first block and opening a device can take arbitrarily long.
    pub fn background(self: *Hub, host: anytype, a: A, op: S, args: V) !V {
        return self.route(host, a, op, args, host.gate.?);
    }

    fn route(self: *Hub, host: anytype, a: A, op: S, args: V, gate: ?*std.Io.Mutex) !V {
        if (j.eq(op, "playback.list")) {
            var list = std.json.Array.init(a);
            for (self.streams.values()) |s| try list.append(try s.describe(a));
            return j.obj(a, .{ .sessions = V{ .array = list }, .device = try self.deviceReport(a) });
        }
        if (j.eq(op, "playback.start")) {
            var name = if (j.get(args, "session")) |v| try j.text(v) else try a.print("audio-{d}", .{self.serial + 1});
            if (j.get(args, "session") == null) {
                while (self.find(name) != null) {
                    self.serial += 1;
                    name = try a.print("audio-{d}", .{self.serial + 1});
                }
            }
            const silence = j.get(args, "silent") orelse V{ .bool = false };
            const wait = j.get(args, "waitReady") orelse V{ .bool = true };
            if (silence != .bool or wait != .bool) return error.ExpectedBoolean;
            const t = if (j.get(args, "t") != null) try seconds(args) else 0;
            var s = try self.start(host, a, name, try j.str(args, "space"), try j.id(try j.field(args, "id")), t, .{
                .player = if (j.get(args, "player")) |v| try j.text(v) else null,
                .source = try Source.parse(args),
                .silence = silence.bool,
                .async_start = gate != null or !wait.bool,
                .length_frames = if (j.get(args, "lengthFrames")) |n| try audio.lengthFrames(try j.number(n)) else null,
            });
            if (!wait.bool) {
                errdefer self.remove(name);
                return s.describe(a);
            }
            if (gate) |lock| {
                const generation = s.generation;
                s.sound.waitReady(host.io, lock);
                s = self.find(name) orelse return error.PlaybackStopped;
                if (s.generation != generation) return error.PlaybackStopped;
            }
            errdefer self.remove(name);
            try s.sound.check();
            return s.describe(a);
        }
        const name = try j.str(args, "session");
        const s = self.find(name) orelse return error.MissingPlayback;
        if (j.eq(op, "playback.stop")) {
            defer self.remove(name);
            s.sound.stop();
            return j.clone(a, try s.describe(a));
        }
        if (j.eq(op, "playback.seek")) try s.sound.seek(try seconds(args)) else if (!j.eq(op, "playback.status")) return error.UnknownOperation;
        return s.describe(a);
    }
};

test "monitor source is a complete view key, exclusive of a player" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const regular = try j.obj(a, .{ .player = j.string("example/player") });
    try std.testing.expect(try Source.parse(regular) == null);
    var args = try j.obj(a, .{ .editor = j.string("example/meter"), .observer = j.string("reader") });
    if (Source.parse(args)) |_| return error.AcceptedIncompleteMonitor else |_| {}
    try args.object.put(a, "viewId", j.string("main"));
    const src = (try Source.parse(args)).?;
    try std.testing.expect(j.eq(src.view_id, "main") and j.eq(src.observer, "reader") and j.eq(src.editor, "example/meter"));
    try args.object.put(a, "player", j.string("example/player"));
    try std.testing.expectError(error.AmbiguousPlaybackSource, Source.parse(args));
}

test {
    _ = output;
}
