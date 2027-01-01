//! Window transport follows either the device stream or a clock started on presentation.
const std = @import("std");
const nui = @import("nanoui");
const ui = nui.ui;
const host = @import("session");
const j = host.j;
const inspector = @import("inspector");
const T = inspector.theme;
const audio = host.playback;
const Ruler = @import("ruler.zig").Ruler;
const ctl = @import("../controls.zig");
const button = ctl.button;
const eq = j.eq;
const Desk = @import("../studio.zig").Desk;
const presentation = @import("presentation.zig");

const Stream = host.playback_sessions.Stream;
const Role = enum { local, owner, following, shared };

pub const State = struct {
    role: Role = .local,
    source: i64 = 0,
    route: u64 = 0,
    choosing: bool = false,
    monitor: ui.TextBuffer = .{},
    pending_seek: ?f64 = null,
    pending_end: ?f64 = null,
    listening: ui.TextBuffer = .{},
    subscription: u64 = 0,
    last_audio: audio.Stats = .{},
    toggled: bool = false,
    /// Moving through controls with Tab gives Space back to them.
    tabbing: bool = false,
    last_focus: u64 = 0,
    seek: ui.TextBuffer = .{},
    audible: bool = false,
    length: ui.TextBuffer = .{},
    playing: bool = false,
    t: f64 = 0,
    start: f64 = 0,
    epoch: u64 = 0,
    preparing: bool = false,
    first_delay_ns: u64 = 0,
    seek_count: u64 = 0,
    preparation: Preparation = .{},

    pub fn deinit(self: *State) void {
        self.monitor.deinit();
        self.seek.deinit();
        self.length.deinit();
        self.listening.deinit();
        self.preparation.job.deinit();
        self.preparation.player.deinit();
    }
};

/// One speculative request per selected destination, made only when a source
/// is known. Never play a prepared block: transport still opens
/// its own decoder cursor and renders the latest revision at the actual seek.
pub const Preparation = struct {
    job: ui.TextBuffer = .{},
    player: ui.TextBuffer = .{},

    pub const Ticket = struct { job: j.S, player: j.S };

    pub fn request(session: *host.Session, a: j.A, space: j.S, id: i64, first: i64, player: j.S) ?Ticket {
        const snapshot = session.borrow(space) orelse return null;
        const revision = j.number(j.get(snapshot.value, "revision") orelse return null) catch return null;
        const args = audio.audioRequest(session, a, space, id, revision, first, audio.window, player) catch return null;
        const stable = a.dupe(u8, player) catch return null;
        var detail: ?j.S = null;
        const receipt = session.call(a, "runtime.prepare", args, &detail) catch return null;
        return .{ .job = j.str(receipt, "job") catch return null, .player = stable };
    }

    pub fn adopt(p: *Preparation, ticket: Ticket) void {
        p.job.set(ticket.job);
        p.player.set(ticket.player);
    }

    pub fn discard(p: *Preparation, d: *Desk) void {
        if (p.job.text().len == 0) return;
        defer p.job.clear();
        var scratch = std.heap.ArenaAllocator.init(std.heap.c_allocator);
        defer scratch.deinit();
        const a = scratch.allocator();
        var detail: ?j.S = null;
        const args = j.obj(a, .{ .space = j.string(d.space), .job = j.string(p.job.text()) }) catch return;
        // A client can already have discarded the job or closed this space.
        _ = d.session().call(a, "job.discard", args, &detail) catch return;
    }

    pub fn select(p: *Preparation, d: *Desk, a: j.A, name: ?j.S) void {
        if (p.job.text().len != 0 and name != null and eq(p.player.text(), name.?)) return;
        p.discard(d);
        const player = name orelse return;
        if (d.play.playing) return;
        const first = audio.frameAt(d.play.t) catch return;
        p.adopt(request(d.session(), a, d.space, d.active, first, player) orelse return);
    }

    pub fn status(p: *Preparation, d: *Desk, a: j.A) ?j.V {
        if (p.job.text().len == 0) return null;
        const args = j.obj(a, .{ .space = j.string(d.space), .job = j.string(p.job.text()) }) catch return null;
        var detail: ?j.S = null;
        return d.session().call(a, "job.status", args, &detail) catch null;
    }
};

pub const Stop = struct { generation: u64, stats: audio.Stats, position: f64 };

pub fn stopped(d: *Desk, s: Stop) void {
    if (d.released or d.play.subscription != s.generation or d.play.listening.text().len == 0) return;
    d.play.last_audio = s.stats;
    if (d.play.source == d.active) d.play.t = s.position else d.play.pending_end = s.position;
    clear(d);
}

pub fn presented(d: *Desk) void {
    // A silent, fixed-cadence observer starts its clock on actual
    // presentation. A sound device never depends on this receipt.
    if (d.play.preparing) if (d.stage.frames.last) |input| {
        if (input.mode == .playing and input.seek_serial == d.play.seek_count) if (d.stage.frames.displayed) |shown| {
            if (shown.t == input.t) {
                const start = audio.now(d.session().io);
                d.play.first_delay_ns = start -| d.play.epoch;
                d.play.epoch = start;
                d.play.preparing = false;
            }
        };
    };
}

pub fn keyInput(d: *Desk, c: *ui.Context) void {
    // Before any control sees it. The last clicked control keeps the
    // focus and would otherwise take the space bar as another click.
    // A window moves the focus on Tab without delivering a key, so watch
    // the focus itself.
    if (c.input.pressed) d.play.tabbing = false else if (c.focus != d.play.last_focus and c.focus != 0 and c.focus_indicated) d.play.tabbing = true;
    d.play.last_focus = c.focus;
    d.play.toggled = !d.files.open and spacebar(d, c);
}

/// Position mapping can release the session gate. Do it before borrowing
/// manifests and the composition for this frame, and resolve the stream
/// again by name *and generation* before sending a seek.
fn mapped(d: *Desk, a: j.A, from: i64, to: i64, t: f64) !f64 {
    if (from == to) return t;
    if (@import("trail.zig").history(d).route != d.play.route) return error.StaleNavigation;
    const cursor = d.frontend.plan.bindings.cursor() orelse return error.NoLocation;
    const session = d.session();
    const result = try session.navigation.mapPosition(session, a, .{
        .space = d.space,
        .observer = d.mount.key.observer,
        .view_id = d.mount.key.view_id,
        .shared = true,
    }, from, to, cursor, t);
    if (!std.math.isFinite(result) or @abs(result) > 1e9) return error.InvalidTime;
    return result;
}

fn position(d: *Desk, a: j.A, stream: *Stream) !f64 {
    if (stream.failure) |err| return err;
    try stream.sound.check();
    if (d.play.pending_seek) |t| {
        d.play.pending_seek = null;
        const seek = try mapped(d, a, d.active, d.play.source, t);
        const live = currentAudio(d) orelse return error.PlaybackStopped;
        try live.sound.seek(seek);
        setPosition(d, t);
        return t;
    }
    return mapped(d, a, d.play.source, d.active, stream.sound.position());
}

pub fn sync(d: *Desk, c: *ui.Context) void {
    if (d.play.pending_end) |t| {
        d.play.pending_end = null;
        d.play.t = mapped(d, c.alloc(), d.play.source, d.active, t) catch |err| {
            d.status(c, err);
            return;
        };
    }
    if (currentAudio(d)) |stream| {
        // Mapping can take longer than the last callback. Only retire a
        // subscription if the position we mapped was already final.
        const completed = stream.sound.completed();
        const subscription = stream.generation;
        const t = position(d, c.alloc(), stream) catch |err| {
            stop(d);
            d.status(c, err);
            return;
        };
        if (currentAudio(d)) |live| {
            if (live.generation != subscription) return;
            d.play.t = t;
            if (completed) {
                // The device has already stopped this port. A follower
                // leaves an external client's final receipt available.
                stop(d);
                d.ruler.settle(d.play.t);
                c.changed = true;
            }
        }
        if (d.frontend.plan.has(.properties) and !d.frontend.plan.has(.monitor)) c.animationFrame();
    } else if (d.play.listening.text().len != 0) stop(d);
}

pub fn currentAudio(d: *Desk) ?*Stream {
    if (d.play.listening.text().len == 0) return null;
    const stream = d.session().playback_hub.find(d.play.listening.text()) orelse return null;
    return if (stream.generation == d.play.subscription) stream else null;
}

fn attach(d: *Desk, stream: *Stream, role: Role) void {
    std.debug.assert(d.play.listening.text().len == 0);
    d.play.toggled = false;
    d.play.subscription = stream.generation;
    d.play.listening.set(stream.name);
    d.play.role = role;
    d.play.source = stream.id;
    d.play.route = @import("trail.zig").history(d).route;
    d.play.choosing = false;
    d.play.pending_end = null;
    stream.viewers += 1;
    if (role == .following) stream.followers += 1;
    d.play.preparing = false;
    d.play.playing = true;
    if (stream.id == d.active) d.play.t = stream.sound.position();
    d.studio.notify(d);
}

pub fn follow(d: *Desk, stream: *Stream) void {
    attach(d, stream, .following);
}

fn clear(d: *Desk) void {
    // A pending Space belonged to the old stream. A simultaneous stop
    // or natural end must never turn that pause into a new playback.
    d.play.toggled = false;
    d.play.role = .local;
    d.play.choosing = false;
    d.play.preparing = false;
    d.play.playing = false;
    d.play.pending_seek = null;
    d.play.listening.clear();
    d.play.monitor.clear();
}

fn disconnect(d: *Desk, end_stream: bool) void {
    defer clear(d);
    d.play.pending_end = null;
    if (currentAudio(d)) |stream| {
        stream.viewers -= 1;
        if (d.play.role == .following) stream.followers -= 1;
        const remove = end_stream or (stream.preview and stream.viewers == 0);
        if (remove) stream.sound.stop();
        d.play.last_audio = stream.sound.stats();
        if (stream.id == d.active) d.play.t = stream.sound.position() else if (end_stream)
            d.play.pending_end = stream.sound.position();
        if (remove) d.session().playback_hub.remove(stream.name);
        d.studio.notify(d);
    }
}

/// Closing a window, changing target or starting a gesture never implicitly
/// pauses a stream owned by another window or by an external client.
pub fn stop(d: *Desk) void {
    disconnect(d, d.play.role == .owner);
}

/// The space bar belongs to the transport unless someone is typing or a
/// focused control wants it.
fn spacebar(d: *Desk, c: *ui.Context) bool {
    if (d.zone != .space or !d.frontend.plan.spacebar or c.focus_is_text or d.usage.open or d.creating.open or d.trail.choosing() or d.trail.busy() or d.play.tabbing) return false;
    if (d.editor) |*ed| if (ed.panel.editing()) return false;
    if (!c.shortcut(.{ .key = ' ' })) return false;
    // Holding the bar down is still one decision.
    return !c.input.repeat;
}

pub fn move(d: *Desk, t: f64) !void {
    if (!std.math.isFinite(t) or @abs(t) > 1e9) return error.InvalidTime;
    if (currentAudio(d)) |stream| {
        if (stream.sound.length_frames != null) {
            // A different cursor ends this audition. Only its owner or
            // an explicit shared controller can cancel the source.
            disconnect(d, d.play.role == .owner or d.play.role == .shared);
            d.play.pending_end = null;
        } else if (d.play.role == .following) {
            disconnect(d, false);
        } else if (stream.id != d.active) {
            // Rendering still borrows the current frame's inputs. Map at
            // the next sync, before touching the source or the local cursor.
            d.play.pending_seek = t;
            return;
        } else try stream.sound.seek(t);
    }
    setPosition(d, t);
}

fn setPosition(d: *Desk, t: f64) void {
    d.play.preparing = false;
    d.play.t = t;
    d.ruler.settle(t);
    d.play.seek_count +%= 1;
    d.play.start = t;
    d.play.epoch = audio.now(d.session().io);
    d.stage.invalidate();
}

pub fn advance(d: *Desk, c: *ui.Context, mods: []const j.V) !void {
    if (d.play.toggled) try togglePlayback(d, c, mods, null);
    const session_ = d.session();
    if (d.play.playing) {
        if (d.play.listening.text().len == 0) {
            d.play.t = if (d.play.preparing) d.play.start else d.play.start + @as(f64, @floatFromInt(audio.now(session_.io) - d.play.epoch)) / 1e9;
        }
        d.ruler.settle(d.play.t);
        c.animationFrame();
    }
}

fn togglePlayback(d: *Desk, c: *ui.Context, mods: []const j.V, length: ?u32) !void {
    d.play.toggled = false;
    c.changed = true;
    if (d.play.playing) return disconnect(d, d.play.role == .owner or d.play.role == .shared);
    d.play.choosing = false;
    const session_ = d.session();
    const a = c.alloc();
    const info = try presentation.resolve(d, c, mods);
    const players = info.players;
    const source = info.sources.items[info.mode];
    try move(d, d.play.t);
    // Playback opens decoders of its own.
    session_.warm.close(d.space);
    const monitor = presentation.audioMonitor(d, source.editor);
    if (monitor != null or players.sound != .none) {
        const hub = &session_.playback_hub;
        var key = d.mount.key.observer;
        while (hub.find(key) != null) {
            hub.serial += 1;
            key = try a.print("{s}-{d}", .{ d.mount.key.observer, hub.serial });
        }
        const stream = hub.start(session_, a, key, d.space, d.active, d.play.t, .{
            .source = if (monitor) |editor| .{
                .editor = editor,
                .observer = d.mount.key.observer,
                .view_id = d.mount.key.view_id,
            } else null,
            .player = if (monitor == null and audio.players.audible(source.present)) source.player else null,
            .silence = d.studio.silent,
            .async_start = true,
            .length_frames = length,
        }) catch |err| {
            d.status(c, err);
            c.changed = true;
            return;
        };
        d.alert.clear();
        stream.preview = true;
        attach(d, stream, .owner);
        if (monitor) |editor| d.play.monitor.set(editor);
    } else {
        if (length != null) return error.NoAudio;
        d.play.playing = true;
        d.play.first_delay_ns = 0;
        d.play.preparing = d.frontend.plan.fps != null and source.editor == null and d.review == null and (eq(source.present, "image") or eq(source.present, "av"));
    }
}

fn candidates(d: *Desk, c: *ui.Context, narrow: bool, compact: bool) !f32 {
    const session = d.session();
    var choices: std.ArrayList(*Stream) = .empty;
    for (session.playback_hub.streams.values()) |stream| {
        if (!eq(stream.space, d.space) or stream.failure != null or stream.sound.completed()) continue;
        if (stream.id != d.active and (d.frontend.plan.bindings.cursor() == null or !session.navigation.hasPath(.{
            .space = d.space,
            .observer = d.mount.key.observer,
            .view_id = d.mount.key.view_id,
            .shared = true,
        }, stream.id, d.active))) continue;
        try choices.append(c.alloc(), stream);
    }
    const count = choices.items.len;
    if (count == 0) {
        d.play.choosing = false;
        return 0;
    }
    const action = ctl.target("transport", "follow");
    if (count == 1) {
        d.play.choosing = false;
        const stream = choices.items[0];
        const label = c.print("跟随 {s} · #{d}", .{ stream.name, stream.id });
        const identity = c.print("follow/{d}", .{stream.generation});
        const width: f32 = if (compact) 90 else 162;
        const clicked = if (narrow or c.text.width(label, T.palette(c).body) + 8 > width) blk: {
            ui.key(c, identity);
            break :blk T.iconTarget(c, "link", label, true, action);
        } else button(c, label, .{ .width = width, .identity = identity, .target = action });
        if (clicked) {
            follow(d, stream);
            c.changed = true;
        }
        return if (narrow) 30 else width + 7;
    }
    const it = ctl.disclosure(c, if (narrow) "跟随" else "选择跟随", c.print("{d} 个播放源", .{count}), .menu_button, d.play.choosing, action);
    if (it.clicked) d.play.choosing = !d.play.choosing;
    if (d.play.choosing) {
        const items = try c.alloc().alloc(nui.kit.MenuItem, count);
        for (choices.items, items) |stream, *item| item.* = .{
            .label = stream.name,
            .id = c.print("{d}", .{stream.generation}),
            .shortcut = c.print("合成 #{d}", .{stream.id}),
        };
        if (nui.kit.menu(c, "follow", &d.play.choosing, it.rect, items, .{ .width = 320 })) |i|
            follow(d, choices.items[i]);
    }
    return if (narrow) 66 else 94;
}

fn controls(d: *Desk, c: *ui.Context, narrow: bool, compact: bool) !f32 {
    if (!d.play.playing) return candidates(d, c, narrow, compact);
    const stream = currentAudio(d) orelse return 0;
    const role = d.play.role;
    var used: f32 = 0;
    if (role == .shared or (role == .owner and stream.viewers > 1)) {
        if (button(c, "脱离", .{ .width = 42, .target = ctl.target("transport", "detach") })) {
            disconnect(d, false);
            return 46;
        }
        used += 46;
    }
    if (role == .shared or role == .following) {
        const shared = role == .shared;
        const tip = c.print("{s} · {s} · 合成 #{d}", .{ if (shared) "共享控制" else "只读跟随", stream.name, stream.id });
        const box = ui.div(c).tooltip(tip, .{});
        defer box.end();
        const label = if (shared) (if (narrow) "只读" else "改为只读") else (if (narrow) "共享" else "共享控制");
        if (button(c, label, .{
            .width = if (narrow) 42 else 72,
            .target = if (shared) ctl.target("transport", "readOnly") else ctl.target("transport", "share"),
        })) {
            if (shared) stream.followers += 1 else stream.followers -= 1;
            d.play.role = if (shared) .following else .shared;
            d.play.pending_seek = null;
            d.studio.notify(d);
        }
        used += if (narrow) @as(f32, 46) else 79;
    }
    return used;
}

fn auditionLength(text: j.S) !u32 {
    const given = std.mem.trim(u8, text, " ");
    if (std.mem.endsWith(u8, given, "f"))
        return audio.lengthFrames(try std.fmt.parseInt(i64, given[0 .. given.len - 1], 10));
    const seconds = @import("../clock.zig").parse(if (given.len == 0) "0.3" else given) orelse return error.InvalidTime;
    return audio.lengthFrames(try audio.frameAt(seconds));
}

// A pointer press gives a closed device a head start. Only the click
// commits a stream, and no redraw extends the idle hold.
fn wakeOnPress(d: *Desk, pressed: bool) void {
    if (!pressed or d.play.playing or !d.play.audible) return;
    const session = d.session();
    const hub = &session.playback_hub;
    if (hub.device) |device| if (device.snapshot().state != .closed) return;
    hub.prewarmDevice(session.io);
}

fn audition(d: *Desk, c: *ui.Context, mods: []const j.V, compact: bool) !void {
    const group = ui.div(c).row().itemsCenter().gap(4).tooltip("从当前位置试听。可填秒数或采样帧数，如 0.3 或 14400f", .{});
    defer group.end();
    const field = ctl.fieldTarget(c, &d.play.length, "0.3 秒", "", if (compact) 70 else 88, ctl.target("transport", "length"));
    var pressed = false;
    const clicked = button(c, "试听", .{
        .width = if (compact) 42 else 54,
        .target = ctl.target("transport", "audition"),
        .identity = c.print("audition/{d}", .{d.target_serial}),
        .started = &pressed,
    });
    wakeOnPress(d, pressed);
    if (clicked or field.submitted) {
        const frames = auditionLength(d.play.length.text()) catch {
            d.alert.set("请输入正时长或采样帧数，例如 0.3 或 14400f");
            c.changed = true;
            return;
        };
        try togglePlayback(d, c, mods, frames);
    }
}

pub fn draw(d: *Desk, c: *ui.Context, mods: []const j.V, stage_width: f32, show_range: bool) !void {
    const ink = T.palette(c);
    const can_audition = d.play.audible and !d.play.playing;
    const remaining = stage_width - @as(f32, if (can_audition) 124 else 0);
    const narrow = remaining < 450;
    const compact = remaining < 660;
    const bar = T.chrome(ui.div(c).wFull().h(52).row().px(if (compact) 7 else 10).gap(if (compact) 4 else 7).itemsCenter().clip());
    defer bar.end();
    const read_only = d.play.role == .following;
    const waiting: ?audio.Stats.Waiting = if (currentAudio(d)) |s| blk: {
        const stats = s.sound.stats();
        break :blk if (s.sound.phase(stats) == .preparing) stats.waitingFor() else null;
    } else null;
    const preparing = waiting != null or d.play.preparing;
    var pressed = false;
    const toggle = button(c, if (read_only) "脱离" else if (preparing) "取消" else if (d.play.playing) "暂停" else "播放", .{
        .primary = true,
        // The first callback may arrive between press and release.
        // Cancelling preparation and pausing control the same stream.
        .identity = if (d.play.playing) c.print("{s}/{d}", .{ if (read_only) "detach" else "pause", d.play.subscription }) else c.print("play/{d}", .{d.target_serial}),
        .started = &pressed,
        .width = if (compact) 42 else null,
        .icon = if (compact) "" else if (read_only) "link" else if (preparing) "" else if (d.play.playing) "pause.fill" else "play.fill",
        .target = if (read_only) ctl.target("transport", "detach") else if (d.play.playing) ctl.target("transport", "pause") else ctl.target("transport", "play"),
    });
    wakeOnPress(d, pressed);
    if (toggle) try togglePlayback(d, c, mods, null);
    const follow_width = try controls(d, c, narrow, compact);
    const reset = !can_audition or remaining - follow_width >= 245;
    if (reset and button(c, if (compact) "归零" else "回到开头", .{
        .width = if (compact) 42 else null,
        .icon = if (compact) "" else "backward.end.fill",
        .target = ctl.target("transport", "reset"),
    })) try move(d, 0);
    const clock_width = if (narrow) std.math.clamp(remaining - @as(f32, if (reset) 188 else 142) - follow_width, 32, 94) else if (compact) @as(f32, 102) else 132;
    const clock = T.surface(ui.div(c).w(clock_width).h(32), .well, 7, null);
    _ = clock.content.row().center().gap(7).clip();
    if (preparing and d.play.playing) {
        if (clock_width >= 76) ctl.led(c, ink.quiet);
        const message: j.S = if (waiting) |stage| switch (stage) {
            .firstBlock => if (clock_width >= 76) "等首块音频" else "首块",
            .device => if (clock_width >= 76) "等设备启动" else "设备",
            .firstCallback => if (clock_width >= 76) "等设备取样" else "取样",
        } else if (clock_width >= 56) "准备中" else "准备";
        ui.text(c, message, ink.detail);
    } else {
        ctl.led(c, if (d.play.playing) ink.accent else ink.quiet);
        ui.text(c, if (d.play.playing) Ruler.live(c, d.play.t) else Ruler.label(c, d.play.t, true), T.tint(ink.number, if (d.play.playing) ink.accent else ink.text));
    }
    clock.end();
    if (can_audition and !d.play.playing) try audition(d, c, mods, compact);
    ui.spacer(c);
    if (show_range and !compact) {
        const range = d.ruler.rangeLabel(c, d.play.t);
        // Reserve the full-size transport controls and gaps first.
        if (c.text.width(range, ink.detail) + 552 + follow_width <= remaining)
            ui.text(c, range, ink.detail);
    }
    if (show_range and !narrow and remaining >= 360 + follow_width) {
        if (T.iconTarget(c, "minus.magnifyingglass", "看更长的时间", true, ctl.target("transport", "wider"))) d.ruler.zoomBy(d.play.t, true);
        if (T.iconTarget(c, "plus.magnifyingglass", "看更短的时间", true, ctl.target("transport", "closer"))) d.ruler.zoomBy(d.play.t, false);
    }
    if (ctl.fieldTarget(c, &d.play.seek, "跳到秒", if (compact) "" else "scope", if (compact) 66 else 88, ctl.target("transport", "seek")).submitted) {
        if (@import("../clock.zig").parse(d.play.seek.text())) |t| {
            try move(d, t);
            d.play.seek.clear();
            d.alert.clear();
        } else d.alert.set("时间写成秒数或「分:秒」，例如 12.5 或 1:05");
        c.changed = true;
    }
}
