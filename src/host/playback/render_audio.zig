//! Render from a pinned graph. Nothing here runs on the device callback.
//! Every PCM window has independent read evidence, including nested calls.
const std = @import("std");
const j = @import("../values.zig");
const media = @import("../delivery/media.zig");
const Modules = @import("../registry/modules.zig").Modules;
const Graph = @import("../evaluation/evaluate.zig").Graph;
const Reads = @import("../editing/reads.zig").Reads;
pub const Snapshot = @import("../environment/store.zig").Snapshot;
const heap = std.heap.c_allocator;

pub const rate = 48000;
pub const Frame = [2]f32;
pub const Monitor = struct { editor: j.S, view: j.V };
const frame_limit = 1 << 51;

pub fn frameAt(seconds: f64) !i64 {
    const scaled = @round(seconds * rate);
    if (!std.math.isFinite(scaled) or @abs(scaled) > frame_limit) return error.InvalidTime;
    return @intFromFloat(scaled);
}

fn request(a: j.A, first: i64, frames: u32) !j.V {
    if (first < -frame_limit or first > @as(i64, frame_limit) - frames) return error.InvalidTime;
    return j.obj(a, .{
        .t = j.V{ .float = @as(f64, @floatFromInt(first)) / rate },
        .rate = j.int(rate),
        .frames = j.int(frames),
    });
}

fn selectAudio(a: j.A, req: *j.V, snapshot: j.V, modules: *Modules, id: i64, player: j.S) !void {
    const comp = try j.comp(a, snapshot, id);
    const declaration = modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
    const format = modules.format(try j.str(declaration, "projection")) orelse return error.MissingFormat;
    const fields = j.get(j.get(format, "request") orelse j.empty, "fields") orelse j.empty;
    if (!fields.object.contains("t")) _ = req.object.swapRemove("t");
    if (media.supportsSignal(format)) {
        try req.object.put(a, "signal", j.string("audio"));
        return;
    }
    // Only an inseparable AV result needs a throwaway raster. A player
    // may produce AV even when the format itself is pure data.
    const native_av = j.eq(j.str(format, "present") catch "", "av");
    const as = if (player.len == 0) "" else blk: {
        const provider = modules.manifest(player) orelse return error.MissingPackage;
        break :blk try j.str(j.get(provider, "player") orelse return error.MissingPlayer, "as");
    };
    if (native_av or j.eq(as, "av")) {
        try req.object.put(a, "width", j.int(1));
        try req.object.put(a, "height", j.int(1));
    }
}

pub fn sound(raw: media.Raw, frames: u32) !media.Audio {
    const audio = raw.audio orelse return error.NoAudio;
    if (audio.rate != rate or audio.frames != frames) return error.InvalidAudioWindow;
    if (audio.channels != 1 and audio.channels != 2) return error.UnsupportedChannelLayout;
    if (audio.pcm.len != frames * @as(usize, audio.channels) * 4) return error.InvalidPCMLength;
    return audio;
}

/// Prepare a waveform request while the registry is available. Its caller
/// may submit the resulting value to an independent observation worker.
pub fn audioRequest(session: anytype, a: j.A, space: j.S, id: i64, revision: i64, first: i64, frames: u32, player: ?j.S) !j.V {
    var req = try request(a, first, frames);
    // A raw observer without a package registry can request only the
    // standard window. Never infer a demand-aware format from its name.
    if (@hasField(@TypeOf(session.*), "modules")) {
        const owner = session.spaces.get(space) orelse return error.MissingSpace;
        try selectAudio(a, &req, owner.store.current(), &owner.modules, id, player orelse "");
    }
    var args = try j.obj(a, .{
        .space = j.string(space),
        .id = j.int(id),
        .revision = j.int(revision),
        .request = req,
    });
    const name = player orelse "";
    if (name.len != 0) try args.object.put(a, "player", j.string(name));
    return args;
}

pub fn readAudio(session: anytype, a: j.A, space: j.S, id: i64, revision: i64, first: i64, frames: u32, player: ?j.S) !media.Audio {
    const args = try audioRequest(session, a, space, id, revision, first, frames, player);
    var detail: ?j.S = null;
    var raw: media.Raw = .{};
    defer raw.deinit();
    _ = session.raw(a, args, &detail, &raw) catch |err| {
        if (detail) |s| std.log.err("合成 #{d} 音频取样失败 {s}", .{ id, s });
        return err;
    };
    return sound(raw, frames);
}

/// Read little-endian samples, including unaligned PCM supplied by plugins.
/// Producers already compensated latency. Leave content time and gain intact.
pub fn decode(raw: media.Raw, out: []Frame) !void {
    const audio = try sound(raw, @intCast(out.len));
    const pcm = std.mem.bytesAsSlice(u32, audio.pcm);
    for (out, 0..) |*pair, i| {
        const from = i * audio.channels;
        pair[0] = @bitCast(std.mem.littleToNative(u32, pcm[from]));
        pair[1] = @bitCast(std.mem.littleToNative(u32, pcm[from + audio.channels - 1]));
    }
}

/// The session alone can acquire a registry. A renderer owns its code handles
/// and visit marks until it stops or the package set changes.
pub const Registry = struct {
    arena: std.heap.ArenaAllocator = .init(heap),
    modules: Modules,
    player: j.S,

    pub fn create(modules: *Modules, snapshot: j.V, player: j.S) !*Registry {
        return createWithMonitor(modules, snapshot, player, null);
    }

    pub fn createWithMonitor(modules: *Modules, snapshot: j.V, player: j.S, monitor: ?Monitor) !*Registry {
        const r = try heap.create(Registry);
        errdefer heap.destroy(r);
        r.* = .{ .modules = undefined, .player = "" };
        errdefer r.arena.deinit();
        const a = r.arena.allocator();
        r.player = try a.dupe(u8, player);
        // A player or monitor belongs to the session, never to the work.
        var packages = try j.copy(a, try j.field(snapshot, "packages"));
        if (player.len != 0) try modules.include(a, &packages, player, 0);
        if (monitor) |m| {
            const split = std.mem.findScalar(u8, m.editor, '/') orelse return error.InvalidEditor;
            const package = m.editor[0..split];
            try modules.authoring(package);
            try modules.include(a, &packages, package, 0);
        }
        r.modules = try modules.snapshot(a, packages);
        if (modules.results) |cache| r.modules.results = cache.retain();
        return r;
    }

    pub fn destroy(r: *Registry) void {
        r.modules.deinit();
        r.arena.deinit();
        heap.destroy(r);
    }
};

// A state hit can bypass asset or upstream reads. Keep the union of the
// reads that produced this state until all PCM derived from it has retired.
// References belong solely to the renderer, never the callback.
const Dependencies = struct {
    arena: std.heap.ArenaAllocator = .init(heap),
    reads: Reads = undefined,
    refs: usize = 1,

    fn create(snapshot: *const Snapshot, modules: *Modules) !*Dependencies {
        const d = try heap.create(Dependencies);
        d.* = .{};
        // There is no writer. Numeric positions follow their new occupant.
        d.reads = .{ .a = d.arena.allocator(), .id = 0, .base = snapshot.value, .pinned = snapshot, .modules = modules };
        return d;
    }

    fn release(d: *Dependencies) void {
        d.refs -= 1;
        if (d.refs != 0) return;
        d.arena.deinit();
        heap.destroy(d);
    }
};

pub const State = struct {
    cache: @import("../evaluation/evaluate.zig").Cache = .{},
    inputs: ?*Dependencies = null,

    /// Cache.capture copied values and moved only plugin-owned resources.
    /// The sole borrowed snapshot pointer is the read base. Verify it even
    /// after the last block associated with this state has been consumed.
    pub fn rebase(state: *State, a: j.A, snapshot: *const Snapshot) !void {
        const inputs = state.inputs orelse return;
        var detail: ?j.S = null;
        inputs.reads.verify(a, snapshot.value, &detail) catch |err| switch (err) {
            error.StaleInput => return state.clear(),
            else => return err,
        };
        inputs.reads.base = snapshot.value;
        inputs.reads.pinned = snapshot;
    }

    pub fn clear(state: *State) void {
        state.cache.deinit();
        if (state.inputs) |d| d.release();
        state.inputs = null;
    }
};

pub const Evidence = struct {
    inputs: ?*Dependencies = null,

    pub fn reads(e: *Evidence) *Reads {
        return &e.inputs.?.reads;
    }

    pub fn deinit(e: *Evidence) void {
        if (e.inputs) |d| d.release();
        e.inputs = null;
    }

    pub fn matches(e: *Evidence, a: j.A, snapshot: j.V) !bool {
        var detail: ?j.S = null;
        e.reads().verify(a, snapshot, &detail) catch |err| switch (err) {
            error.StaleInput => return false,
            else => return err,
        };
        return true;
    }

    pub fn render(e: *Evidence, state: *State, a: j.A, registry: *Registry, pinned: *const Snapshot, monitor: ?Monitor, id: i64, first: i64, out: []Frame, detail: *?j.S, cancel: *const std.atomic.Value(bool)) !void {
        const snapshot = pinned.value;
        e.deinit();
        const deps = state.inputs orelse try Dependencies.create(pinned, &registry.modules);
        state.inputs = null;
        e.inputs = deps;
        var raw: media.Raw = .{};
        var graph = Graph{
            .access = .sequence,
            .sharing = .off,
            .cancel = cancel,
            .a = a,
            .snapshot = snapshot,
            .pinned = pinned,
            .modules = &registry.modules,
            .scope = @import("../evaluation/evaluate.zig").Scope.tracking(&deps.reads),
            .detail = detail,
            .raw = &raw,
            .borrow_raw = true, // decode below finishes before graph.deinit
        };
        defer graph.deinit();
        state.cache.restore(&graph.pool, a);
        var req = try request(a, first, @intCast(out.len));
        if (monitor) |m| {
            if (!Graph.canMonitor(try graph.editor(id, m.editor))) return error.MonitorUnavailable;
            if (!try graph.accepts(id, "t")) _ = req.object.swapRemove("t");
            try req.object.put(a, "signal", j.string("audio"));
            _ = try graph.draw(id, req, m.editor, m.view);
        } else {
            try selectAudio(a, &req, snapshot, &registry.modules, id, registry.player);
            _ = if (registry.player.len > 0) try graph.play(id, req, registry.player) else try graph.observation(id, req);
        }
        try decode(raw, out);
        // Bound historical read evidence even when query keys change at
        // every sample. Discarding a cache does not invalidate queued PCM.
        if (graph.pool.states.count() != 0 and deps.arena.queryCapacity() <= 1024 * 1024) {
            state.cache.capture(&graph.pool);
            if (state.cache.pool.states.count() != 0) {
                deps.refs += 1;
                state.inputs = deps;
            }
        }
    }
};
