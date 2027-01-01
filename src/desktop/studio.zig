//! Native windows share a Session, with independent views and optional shared transport.
//! The home page is a view over environments. A workspace has its own lifetime.
const std = @import("std");
const nui = @import("nanoui");
const ui = nui.ui;
const host = @import("session");
const j = host.j;
const inspector = @import("inspector");
const T = inspector.theme;
const Editor = @import("editor.zig").Editor;
const Canvas = @import("canvas.zig").Canvas;
const Library = @import("home/library.zig").Library;
const Tasks = @import("task_list.zig").Tasks;
const TextCut = @import("text_cut.zig").TextCut;
const Create = @import("home/create.zig").Create;
const Ruler = @import("workspace/ruler.zig").Ruler;
const dialogs = @import("dialogs.zig");
const recent = @import("home/recent.zig");
const Organize = @import("home/organize.zig").Organize;
const Waveform = @import("waveform.zig").Waveform;
const observation = @import("observation.zig");
const named = @import("workspace/desk_views.zig");
const view_files = @import("workspace/view_files.zig");
const S = j.S;
const Session = host.Session;
const ctl = @import("controls.zig");
const errors = @import("errors.zig");
const button = ctl.button;
const eq = j.eq;
const Zone = enum { home, plugins, space };
const front = @import("frontends.zig");
const Route = front.Route;
const home = @import("home/start.zig");
const render = @import("workspace/render.zig");
const presentation = @import("workspace/presentation.zig");
const monitor = @import("workspace/monitor.zig");
const transport = @import("workspace/transport.zig");
const trail = @import("workspace/trail.zig");

/// A full-size review holds the source's prepared display or its GPU texture.
/// A cropped/resized preview owns only its requested rendition.
const Review = struct {
    frame: i64,
    picture: host.media.Image,

    fn load(session: *Session, space: S, frame: i64) !Review {
        const lease = try session.frames.borrow(space, frame);
        defer lease.release();
        return .{ .frame = frame, .picture = try lease.presentation(observation.bgra) };
    }

    fn release(self: Review) void {
        self.picture.release();
    }

    pub fn show(self: Review, c: *ui.Context, backdrop: T.Backdrop) void {
        const box = ui.div(c).sizeFull().clip().control().center();
        defer box.end();
        c.node(box.index).layout_dependent = true;
        ui.access.describe(c, box.index, .{ .role = .image, .label = c.print("只读帧 #{d}", .{self.frame}) });
        const area = c.interact(box.index, .{}).rect orelse return;
        const aspect = @as(f32, @floatFromInt(self.picture.width)) / @as(f32, @floatFromInt(self.picture.height));
        const rect = Canvas.fit(area, aspect);
        if (rect.w <= 0 or rect.h <= 0) return;
        const under = ui.canvas(c, .{ .absolute = true, .width = .fill, .height = .fill });
        backdrop.paint(under, Canvas.fit(.{ .w = under.size.w, .h = under.size.h }, aspect), 12);
        ui.texture(c, .{ .width = .{ .px = rect.w }, .height = .{ .px = rect.h } }, observation.texture(self.picture), .{ 0, 0, 1, 1 }, 1);
    }
};

const Studio = struct {
    app: *nui.App,
    session: *Session,
    runtime: S,
    silent: bool = false,
    windows: std.ArrayList(*Desk) = .empty,
    next_observer: u64 = 0,
    endpoint: ?*host.attach_ipc.Desktop = null,
    observations: *observation.Pool = undefined,
    gate: std.Io.Mutex = .init,
    ui_depth: usize = 0,
    stops: std.ArrayList(transport.Stop) = .empty,

    // A window briefly coordinates live controls and observer changes.
    // A form borrows its own snapshot during layout. Requests execute on
    // independent workers. A synchronous new-window callback can nest.
    fn enterUI(self: *Studio) void {
        if (self.ui_depth == 0) {
            self.gate.lockUncancelable(self.session.io);
            self.applyStops();
        }
        self.ui_depth += 1;
    }
    fn leaveUI(self: *Studio) void {
        self.ui_depth -= 1;
        if (self.ui_depth == 0) self.gate.unlock(self.session.io);
    }

    fn ready(raw: ?*anyopaque) callconv(.c) void {
        const self: *Studio = @ptrCast(@alignCast(raw orelse return));
        const desktop = self.endpoint orelse return;
        if (desktop.poll()) self.notify(null);
    }

    fn mounted(self: *Studio, space: S, key: named.Address) ?*Desk {
        for (self.windows.items) |desk| {
            if (!desk.released and eq(desk.space, space) and desk.mount.key.eql(key)) return desk;
        }
        return null;
    }

    fn add(self: *Studio, key: S, id: i64, restored: ?named.Address, initial: ?transport.Preparation.Ticket) !*Desk {
        const a = self.session.permanent;
        const d = try a.create(Desk);
        d.* = .{ .studio = self };
        d.library.runtime_path = self.runtime;
        d.dialog = .{ .owner = d, .scope = Desk.scopeForDialog };
        d.library.dialogs = &d.dialog;
        d.organize.dialogs = &d.dialog;

        d.tasks.audio.silent = self.silent;
        d.tasks.audio.async_start = true;

        try self.windows.append(a, d);
        errdefer {
            _ = self.windows.pop();
            d.release();
        }
        if (restored) |address| {
            var scratch = std.heap.ArenaAllocator.init(std.heap.page_allocator);
            defer scratch.deinit();
            try d.mountView(scratch.allocator(), key, address);
        } else if (key.len > 0) try d.enter(key, id);
        if (initial) |ticket| d.play.preparation.adopt(ticket);
        const name = if (self.windows.items.len == 1) "Cutrans" else try a.print("Cutrans  ·  视图 {d}", .{self.windows.items.len});
        var view = ui.View.init(d, Desk.view);
        view.after_frame = Desk.presented;
        d.window = try self.app.newWindow(.{ .title = name, .width = 1280, .height = 800, .min_width = 840, .min_height = 600, .content = .{ .view = view }, .on_close = .{ .ctx = d, .func = Desk.closed } });
        return d;
    }
    // A stop may come from either thread. Copy only the final counters.
    // Never carry a Stream pointer or enter NanoUI on the command thread.
    fn finished(ctx: *anyopaque, s: *const host.playback_sessions.Stream) void {
        if (s.viewers == 0) return;
        const self: *Studio = @ptrCast(@alignCast(ctx));
        self.stops.append(std.heap.c_allocator, .{
            .generation = s.generation,
            .stats = s.sound.stats(),
            .position = s.sound.position(),
        }) catch std.log.warn("Unable to record final playback counters", .{});
    }
    fn applyStops(self: *Studio) void {
        for (self.stops.items) |s| {
            for (self.windows.items) |d| transport.stopped(d, s);
        }
        self.stops.clearRetainingCapacity();
    }
    pub fn notify(self: *Studio, except: ?*Desk) void {
        for (self.windows.items) |d| {
            if (d == except) continue;
            if (d.window) |w| if (w.surface) |s| s.ctx.requestFrameFromAnyThread();
        }
    }
    fn dispatch(ctx: *anyopaque, a: j.A, op: S, args: j.V, peer: ?host.transport.Connection) anyerror!j.V {
        const self: *Studio = @ptrCast(@alignCast(ctx));
        var detail: ?S = null;
        const reply = if (eq(op, "frame.show")) self.showFrame(a, args) else self.observations.core.dispatch(self.session, a, op, args, &detail, peer);
        return reply catch |err| {
            return j.obj(a, .{ .err = j.string(@errorName(err)), .message = j.string(try a.print("{s} {s} {s}", .{ op, @errorName(err), detail orelse "" })) });
        };
    }
    fn showFrame(self: *Studio, a: j.A, args: j.V) !j.V {
        const space = try j.str(args, "space");
        const observer = if (j.get(args, "observer")) |o| try j.text(o) else null;
        const view_id = if (j.get(args, "viewId")) |v| try j.text(v) else null;
        // Pixel conversion runs on the command thread, outside the session
        // lock. Never free a texture that NanoUI could still be presenting.
        const review = if (j.get(args, "frame")) |f| try Review.load(self.session, space, try j.id(f)) else null;
        errdefer if (review) |r| r.release();
        self.gate.lockUncancelable(self.session.io);
        defer self.gate.unlock(self.session.io);
        if (!self.session.spaces.contains(space)) return error.NoDesktop;
        for (self.windows.items) |d| {
            if (d.released or d.zone != .space or !eq(d.space, space) or !d.frontend.plan.has(.monitor) or d.active == 0) continue;
            if (observer) |name| if (!eq(name, d.mount.key.observer)) continue;
            if (view_id) |name| if (!eq(name, d.mount.key.view_id)) continue;
            if (review != null and d.stage.active()) return error.ActiveGesture;
            const reply = try j.obj(a, .{
                .observer = j.string(try a.dupe(u8, d.mount.key.observer)),
                .viewId = j.string(try a.dupe(u8, d.mount.key.view_id)),
                .frame = if (review) |r| j.int(r.frame) else j.V.null,
            });
            d.queueReview(review);
            return reply;
        }
        return error.NoDesktop;
    }
    fn disconnect(ctx: *anyopaque, client: S) void {
        const self: *Studio = @ptrCast(@alignCast(ctx));
        self.gate.lockUncancelable(self.session.io);
        defer self.gate.unlock(self.session.io);
        self.session.disconnect(client);
    }
    fn release(self: *Studio) void {
        for (self.windows.items) |d| d.release();
        self.stops.deinit(std.heap.c_allocator);
    }
};

pub const Desk = struct {
    frontend: front.Workspace = .{},
    dialog: dialogs.Dialogs = .{},
    studio: *Studio,
    mount: named.Mount = .{},
    files: view_files.Manager = .{},
    continue_editing: bool = false,
    window: ?*nui.Window = null,
    released: bool = false,
    zone: Zone = .home,
    route: Route = .{},
    surfaces: @import("workspace/view_surface.zig").Surfaces = .{},
    space: S = "",
    active: i64 = 0,
    editor: ?Editor = null,
    stage: Canvas = .{},
    review: ?Review = null,
    pending_review: ?Review = null,
    review_changed: bool = false,
    play: transport.State = .{},
    sound_prepared: bool = false,
    trail: trail.State = .{},
    library: Library = .{},
    tasks: Tasks = .{},
    organize: Organize = .{},
    cut: TextCut = .{},
    usage: @import("home/shared_sources.zig").Shared = .{},
    wave: Waveform = .{},
    value: observation.Value = .{},
    env_name: ui.TextBuffer = .{},
    filter: ui.TextBuffer = .{},
    creating: Create = .{},
    ruler: Ruler = .{},
    tools: ?inspector.Panel = null,
    views_open: bool = false,
    /// Only list one group. The group itself is part of the environment,
    /// looking at one of them is not.
    group: ui.TextBuffer = .{},
    group_open: bool = false,
    known: recent.Environments = .{},
    alert: @import("diagnostic.zig").Notice = .{},
    confirm: bool = false,
    reveal_active: bool = false,
    list_height: f32 = 0,
    press: ?struct { serial: u64, layout: u64, revision: i64 } = null,

    framing: ?usize = null,
    backdrop: T.Backdrop = .gray,
    command: observation.Lane = .{},
    command_at: u64 = 0,
    target_serial: u64 = 0,
    view_key: ui.TextBuffer = .{},

    pub fn session(d: *Desk) *Session {
        return d.studio.session;
    }

    /// Borrowed until the session gate is released or the revision changes.
    pub fn snapshot(d: *Desk) !*const host.Snapshot {
        return d.session().borrow(d.space) orelse error.MissingSpace;
    }

    pub const monitorSettings = presentation.monitorSettings;
    pub const monitorDeclaration = presentation.monitorDeclaration;

    fn closed(ptr: *anyopaque, _: *nui.Window) void {
        const d: *Desk = @ptrCast(@alignCast(ptr));
        d.studio.enterUI();
        defer d.studio.leaveUI();
        d.window = null;
        d.release();
    }
    fn release(d: *Desk) void {
        if (d.released) return;
        d.released = true;
        d.surfaces.deinit(d.session());
        d.frontend.deinit();
        d.files.deinit();
        d.command.cancel();
        d.dialog.deinit();
        d.detach();
        if (d.review) |review| review.release();
        d.review = null;
        d.play.deinit();
        d.stage.deinit();
        d.wave.deinit();
        d.value.deinit();
        d.tasks.deinit();
        d.library.deinit();
        d.organize.deinit();
        d.cut.deinit();
        d.filter.deinit();
        d.creating.deinit();
        if (d.tools) |*tools| tools.deinit();
        d.known.deinit();
        d.group.deinit();
        d.env_name.deinit();
        d.alert.deinit();
        d.view_key.deinit();
    }
    pub fn queueReview(d: *Desk, review: ?Review) void {
        if (d.pending_review) |old| old.release();
        d.pending_review = review;
        d.review_changed = true;
    }
    fn applyReview(d: *Desk) void {
        if (!d.review_changed) return;
        if (d.review) |old| old.release();
        d.review = d.pending_review;
        d.pending_review = null;
        d.review_changed = false;
        if (d.review != null) d.stage.cancel();
    }
    pub fn pauseViews(d: *Desk) void {
        d.play.preparing = false;
        d.queueReview(null);
        d.stage.cancel();
        d.wave.deinit();
        d.value.deinit();
        d.organize.pause();
        if (d.tools) |*tools| tools.cancel();
        if (d.editor) |*ed| ed.cancel();
        d.tasks.deinit();
    }
    pub fn detach(d: *Desk) void {
        d.resetTarget();
        d.mount.detach(d.session(), d.space);
    }

    fn resetTarget(d: *Desk) void {
        d.usage.reset();
        d.target_serial +%= 1;
        transport.stop(d);
        d.resetOutput();
        d.pauseViews();
        trail.reset(d);
        if (d.editor) |*ed| ed.deinit();
        d.editor = null;
        d.active = 0;
        d.view_key.clear();
        d.framing = null;
        d.ruler = .{};
        d.play.t = 0;
        d.play.seek.clear();
        d.stage.invalidate();
    }
    pub fn resetOutput(d: *Desk) void {
        d.play.preparation.discard(d);
        d.play.audible = false;
        d.sound_prepared = false;
    }
    // Ask once per target. A redraw or a view edit must not reopen a unit
    // that has expired or been released through runtime.trim.
    pub fn prepareOutput(d: *Desk) void {
        if (d.sound_prepared or d.zone != .space) return;
        d.sound_prepared = true;
        d.session().playback_hub.prewarmDevice(d.session().io);
    }
    pub fn select(d: *Desk, id: i64) !void {
        if (d.active == id) return;
        d.resetTarget();
        if (id != 0) {
            // Start the default output while the workspace and window are
            // still being built. Do not infer sound from a time axis.
            d.sound_prepared = prepareTarget(d.session(), d.space, id) != null;
            d.editor = try Editor.init(d.session(), d.space, id);
            d.editor.?.embedded = true;
        }
        d.active = id;
        d.route = d.frontend.plan.open_route;
        d.alert.clear();
    }
    fn beginSpace(d: *Desk, key: S) !void {
        const entry = d.session().spaces.getEntry(key) orelse return error.MissingSpace;
        if (!eq(d.space, key)) {
            d.detach();
            d.space = entry.key_ptr.*;
            d.filter.clear();
            d.creating.open = false;
            d.group.clear();
            d.confirm = false;
            d.route = d.frontend.plan.open_route;
        }
        d.zone = .space;
        d.reveal_active = true;
    }
    pub fn enter(d: *Desk, key: S, id: i64) !void {
        try d.beginSpace(key);
        if (id != 0 or d.active == 0) try d.select(try initialTarget(d.session(), key, id));
        if (!d.mount.mounted()) try d.mount.create(d.session(), d.space, d.sharedState(), &d.studio.next_observer);
    }
    /// The versions this window works with. Outside a space, the newest.
    pub fn plugins(d: *Desk) *host.Modules {
        return d.session().modulesOf(d.space);
    }
    pub fn status(d: *Desk, c: *ui.Context, err: anyerror) void {
        const info = d.session().reason(d.space);
        defer d.session().clearReason(d.space);
        d.alert.failure(c.alloc(), err, info);
    }
    pub fn call(d: *Desk, a: j.A, op: S, data: anytype) !j.V {
        var detail: ?S = null;
        const v = d.session().call(a, op, try j.obj(a, data), &detail) catch |err| {
            if (detail) |msg| d.session().modules.diagnostic = msg;
            return err;
        };
        d.alert.clear();
        d.studio.notify(d);
        return v;
    }
    pub fn zoneTo(d: *Desk, z: Zone) void {
        if (d.zone != z) {
            d.target_serial +%= 1;
            trail.cancelNavigation(d, false);
        }
        d.pauseViews();
        d.zone = z;
        d.alert.clear();
        d.confirm = false;
    }
    // Observe only the final layout pass. Neither the frame registry nor the
    // stream needs the shared session lock for this handoff.
    fn presented(ptr: *anyopaque, c: *ui.Context) void {
        const d: *Desk = @ptrCast(@alignCast(ptr));
        if (d.released) return;
        d.stage.presented(c);
        transport.presented(d);
        d.surfaces.presented(c);
        if (d.editor) |*ed| {
            ed.measure(c);
            ed.views.presented(c);
        }
    }
    fn view(d: *Desk, c: *ui.Context) void {
        if (d.released) return;
        defer if (!d.released and d.studio.ui_depth == 0) d.dialog.present();
        T.adopt(c);
        transport.keyInput(d, c);
        const ink = T.palette(c);
        const root = ui.div(c).sizeFull().bg(ink.dark);
        defer root.end();
        if (c.input.pressed) d.press = null;
        d.sessionFrame(c);
        if (c.input.released) d.press = null;
        if (d.studio.ui_depth == 0) observation.afterView();
        if (d.alert.text().len > 0) {
            const foot = T.chrome(ui.div(c).wFull().h(40).px(16).row().itemsCenter().gap(10));
            ui.icon(c, "exclamationmark.triangle.fill", .{ .size = 14, .color = ink.error_text });
            d.alert.show(c, "studio", d.alert.text(), null);
            if (button(c, "知道了", .{})) d.alert.clear();
            foot.end();
        }
    }
    fn sessionFrame(d: *Desk, c: *ui.Context) void {
        d.studio.enterUI();
        defer d.studio.leaveUI();
        d.surfaces.begin();
        defer d.surfaces.end(d.session());
        d.applyReview();
        if (d.studio.ui_depth == 1) d.session().repository.pump(d.session());
        if (d.space.len > 0 and !d.session().spaces.contains(d.space)) {
            if (d.files.open) d.files.close(c);
            d.detach();
            d.space = "";
            d.zone = .home;
        }
        d.session().clearReason(d.space);
        // The registered target changes atomically with the history, sometimes
        // before the worker signals completion. Adopt its local controls first.
        trail.pollNavigation(d, c) catch |err| d.status(c, err);
        if (!d.trail.busy()) d.pullView(c) catch |err| d.status(c, err);
        transport.sync(d, c);
        const changes = d.session().library.changes;
        const serial = d.session().serial;
        const rev = d.currentRevision();
        const where = d.zone;
        d.dialog.window = d.window;
        if (d.dialog.take()) |answer| {
            var owned = answer;
            defer owned.deinit();
            d.answered(c, answer) catch |err| d.status(c, err);
            c.changed = true;
        }
        d.cut.poll(c, d.session());
        d.collectCopy(c) catch |err| d.status(c, err);
        d.collect(c) catch |err| d.status(c, err);
        d.draw(c) catch |err| d.status(c, err);
        if (!d.trail.busy() and d.mount.mounted() and d.session().spaces.contains(d.space)) {
            if (d.mount.push(d.session(), c.alloc(), d.space, d.sharedState())) |accepted| {
                if (!accepted) c.changed = true;
            } else |err| {
                // A conflicting gesture must not redirect the next press.
                d.mount.generation = null;
                d.status(c, err);
                c.changed = true;
            }
        }
        if (observation.takePublished() or changes != d.session().library.changes or d.currentRevision() != rev or serial != d.session().serial) {
            d.studio.notify(d);
            c.changed = true;
        }
        if (where != d.zone) c.changed = true;
    }
    pub fn sharedState(d: *Desk) named.State {
        return .{
            .id = d.active,
            .t = d.play.t,
            .selection = if (d.editor) |*ed| ed.selection.value else .{},
            .selection_generation = if (d.editor) |*ed| ed.selection.generation else 0,
            .aspect = d.framing,
            .extent = d.ruler.span(),
            .origin = d.ruler.first,
            .source = d.view_key.text(),
            .bindings = d.frontend.plan.bindings,
        };
    }

    fn pullView(d: *Desk, c: *ui.Context) !void {
        if (!d.mount.mounted()) return;
        trail.reconcile(d);
        const state = try d.mount.pull(d.session(), c.alloc(), d.space, d.frontend.plan.bindings) orelse return;
        errdefer d.mount.generation = null;
        const changed = state.id != d.active;
        if (changed) try d.select(state.id);
        if (state.bindings.transport != null and (changed or state.t != d.play.t)) {
            try transport.move(d, state.t);
            d.play.seek.clear();
        }
        if (state.bindings.transport != null) {
            d.ruler.duration = state.extent;
            d.ruler.first = state.origin;
        }
        if (state.bindings.monitor != null) d.framing = state.aspect;
        if (state.bindings.monitor != null and !eq(state.source, d.view_key.text())) {
            d.stage.cancel();
            d.view_key.set(state.source);
        }
        if (d.editor) |*ed| {
            ed.t = d.play.t;
            if (changed or !sameSelection(ed.selection.value, state.selection)) {
                try ed.selection.set(state.selection);
                ed.views.initial_selection = null;
                ed.panel.reveal_selection = state.selection.keys.len > 0;
                ed.panel.initial_selection_handled = true;
            }
            d.mount.selection_generation = ed.selection.generation;
        }
    }

    fn sameSelection(l: inspector.Selection, r: inspector.Selection) bool {
        if (!eq(l.path, r.path) or l.keys.len != r.keys.len) return false;
        for (l.keys, r.keys) |x, y| if (!eq(x, y)) return false;
        return true;
    }

    fn mountView(d: *Desk, a: j.A, space: S, key: named.Address) !void {
        // Attach first so a missing or just-closed destination cannot drop
        // the current view. Leave its state and navigation in the session.
        const next = try named.Mount.attach(d.session(), a, space, key);
        if (eq(d.space, space)) d.detach();
        try d.beginSpace(space);
        d.mount = next;
        d.views_open = false;
    }

    fn activate(d: *Desk) void {
        if (d.zone != .space) d.zoneTo(.space);
        if (d.window) |win| {
            if (!d.studio.app.flags.hidden) win.focus();
            if (win.surface) |surface| surface.ctx.requestFrameFromAnyThread();
        }
    }

    fn switchView(d: *Desk, c: *ui.Context, key: named.Address) !void {
        if (d.studio.mounted(d.space, key)) |desk| return desk.activate();
        try d.mountView(c.alloc(), d.space, key);
        c.changed = true;
        try d.pullView(c);
    }

    fn fileScope(d: *Desk) view_files.Scope {
        return .{ .session = d.session(), .key = d.mount.key, .space = d.space, .id = d.active };
    }

    fn resumeViews(d: *Desk, c: *ui.Context, space: S, result: j.V) !void {
        const views = try j.list(try j.field(result, "views"));
        const warning = try view_files.warnings(c.alloc(), result);
        if (views.len == 0) {
            try d.enter(space, 0);
            d.alert.set(if (warning.len != 0) warning else "还没有记住视图，已按普通方式打开。");
            return;
        }
        // Restore in the recorded order. Never create a temporary stage first:
        // it could occupy the name of the very view we intend to restore.
        const first = try named.Address.from(views[0]);
        const primary = d.studio.mounted(space, first) orelse blk: {
            try d.mountView(c.alloc(), space, first);
            try d.pullView(c);
            break :blk d;
        };
        for (views[1..]) |record| {
            const key = try named.Address.from(record);
            if (d.studio.mounted(space, key)) |other| {
                other.activate();
            } else _ = try d.studio.add(space, 0, key, null);
        }
        primary.activate();
        if (warning.len != 0) primary.alert.set(warning);
    }
    fn draftSummary(d: *Desk) TextCut.Summary {
        var counts = d.cut.summary(d.space);
        if (d.editor) |*ed| {
            if (ed.submission.task != null) counts.pending += 1;
            if (ed.preview or ed.panel.hasDraft()) {
                counts.drafts += 1;
                if (ed.failure) |err| {
                    if (err == error.Conflict or err == error.StaleRevision or err == error.StaleInput) counts.conflicts += 1;
                }
            }
        }
        return counts;
    }

    pub fn currentRevision(d: *Desk) i64 {
        const state = d.session().borrow(d.space) orelse return -1;
        return (j.get(state.value, "revision") orelse return -1).integer;
    }
    fn collectCopy(d: *Desk, c: *ui.Context) !void {
        const id = try d.organize.pollCopy(c, d.space) orelse return;
        if (d.zone != .space or !d.frontend.plan.has(.collection)) return;
        const source = d.session().borrow(d.space) orelse return;
        _ = j.comp(c.alloc(), source.value, id) catch return;
        try d.select(id);
        d.reveal_active = true;
    }
    fn scopeForDialog(ctx: *anyopaque) dialogs.Scope {
        const d: *Desk = @ptrCast(@alignCast(ctx));
        return .{
            .space = d.space,
            .active = d.active,
            .observer = if (d.editor) |*ed| ed.observer else "",
            .revision = d.currentRevision(),
        };
    }
    fn answered(d: *Desk, c: *ui.Context, answer: dialogs.Answer) !void {
        const scope = answer.scope;
        const same = eq(scope.space, d.space) and scope.active == d.active and
            eq(scope.observer, if (d.editor) |*ed| ed.observer else "");
        if (answer.action == .export_job and answer.values.len == 0 and same) {
            // A native sheet can outlive the inspector frame and takes
            // keyboard focus. Cancelling must not lose the entered arguments.
            if (d.editor) |*ed| if (!ed.panel.editing()) {
                const job = answer.job.?;
                _ = ed.panel.arguments.reset(.retain_capacity);
                const owned = ed.panel.arguments.allocator();
                ed.panel.output_path.clear();
                ed.panel.draft = .{
                    .name = try owned.dupe(u8, try j.str(job, "name")),
                    .args = try j.clone(owned, try j.field(job, "args")),
                    .fixed = answer.fixed_args,
                    .revision = @intCast(scope.revision),
                };
            };
        }
        if (answer.failure) |err| return err;
        if (answer.values.len == 0) return;
        const a = c.alloc();
        const value = answer.values[0];
        switch (answer.action) {
            .install_files, .install_folder, .repository => return d.library.picked(d.session(), a, answer),
            .import_env => return d.dialog.prompt(.name_env, value, "本机环境名称", std.fs.path.basename(value)),
            .name_env => {
                return d.submit(c, "env.import", try j.obj(a, .{ .environment = j.string(value), .path = j.string(answer.arg) }));
            },
            .export_env => {
                return d.submit(c, "env.export", try j.obj(a, .{ .environment = j.string(answer.arg), .path = j.string(value) }));
            },
            else => {},
        }
        // The sheet owns no Session lock. A closed space or a switched
        // observer must never redirect this action to another composition.
        if (!same) return error.StaleRevision;
        switch (answer.action) {
            .rename => _ = try d.call(a, "rename", .{ .space = j.string(d.space), .id = j.int(d.active), .revision = j.int(scope.revision), .title = j.string(value) }),
            .create => try d.createWith(c, answer.arg, value),
            .material => try monitor.fillAt(d, c, answer.arg, value, scope.revision),
            .field => {
                const added = try d.call(a, "asset.import", .{ .space = j.string(d.space), .path = j.string(value) });
                try d.submit(c, "patch", try j.obj(a, .{
                    .space = j.string(d.space),
                    .id = j.int(d.active),
                    .revision = j.int(scope.revision),
                    .patches = try answer.field.?.patches(a, .{ .absolute = try j.field(added, "id") }),
                }));
            },
            .import_asset => {
                d.organize.import_path.set(value);
                d.organize.from_sheet = true;
            },
            .export_asset => d.organize.media_path.set(value),
            .export_job => {
                if (scope.revision != d.currentRevision()) return error.StaleRevision;
                var job = try j.copy(a, answer.job.?);
                try job.object.put(a, "output", j.string(value));
                try job.object.put(a, "space", j.string(scope.space));
                try d.submit(c, "job.start", job);
            },
            .save_as => d.organize.export_path.set(value),
            else => unreachable,
        }
    }
    fn draw(d: *Desk, c: *ui.Context) !void {
        const ink = T.palette(c);
        const a = c.alloc();
        const previous_zone = d.zone;
        var layout_failure: ?anyerror = null;
        if (d.zone == .space) {
            const previous = d.frontend.generation;
            d.frontend.get(d.session(), c, d.active, d.route, d) catch |err| {
                layout_failure = err;
            };
            // A newly mounted GUI owns its bindings. Pull existing instances
            // before the first paint, without submitting a stale local value.
            if (previous != d.frontend.generation and d.mount.mounted() and !d.trail.busy()) {
                const record = d.session().views.get(d.space, d.mount.key.observer, d.mount.key.view_id) orelse return error.MissingView;
                if (record.id == d.active and d.mount.generation == record.generation and try d.sharedState().needsRestore(a, record.states, if (d.frontend.cursor_changed and !d.play.playing) record.position else null)) {
                    d.mount.generation = null;
                    try d.pullView(c);
                }
            }
            if (layout_failure == null) d.route = d.frontend.plan.route;
        }
        const chrome = d.zone != .space or layout_failure != null or d.frontend.plan.chrome;
        if (chrome) {
            const compact = c.size.w < 900;
            const bar = T.chrome(ui.div(c).wFull().row().h(54).px(if (compact) 8 else 16).itemsCenter().gap(if (compact) 4 else 8).clip());
            defer bar.end();
            if (!compact) {
                ctl.tile(c, "waveform", 32, true);
                ui.text(c, "Cutrans", ink.title);
                ui.div(c).w(14).end();
            }
            if (button(c, "首页", .{ .target = ctl.target("studio", "home"), .icon = if (compact) "" else "house", .tab = true, .selected = d.zone == .home })) d.zoneTo(.home);
            if (button(c, "插件", .{ .target = ctl.target("studio", "plugins"), .icon = if (compact) "" else "puzzlepiece.extension", .tab = true, .selected = d.zone == .plugins })) d.zoneTo(.plugins);
            if (d.space.len > 0) {
                if (button(c, "编辑空间", .{ .target = ctl.target("studio", "workspace"), .icon = if (compact) "" else "rectangle.split.3x1", .tab = true, .selected = d.zone == .space })) d.zoneTo(.space);
                if (d.session().spaces.get(d.space)) |sp| {
                    ui.icon(c, "chevron.right", .{ .size = 10, .color = ink.quiet });
                    const label = home.envLabel(sp.environment);
                    const name = ui.div(c).wFull().clip().tooltip(label, .{});
                    ui.text(c, label, ink.body);
                    name.end();
                }
            } else ui.spacer(c);
            if (d.zone == .space) {
                const history = d.session().history(d.space) orelse return error.MissingSpace;
                const saved = @import("persistence.zig").label(c, d.session(), d.space);
                const drafts = d.draftSummary();
                var local: S = "";
                if (drafts.drafts != 0) local = c.print("本窗口 {d} 份草稿", .{drafts.drafts});
                if (drafts.conflicts != 0) local = c.print("{s} · {d} 份冲突", .{ local, drafts.conflicts });
                if (drafts.pending != 0) local = c.print("{s}{d} 份提交中", .{ if (local.len == 0) "本窗口 " else c.print("{s} · ", .{local}), drafts.pending });
                const note_text = if (local.len == 0) saved else c.print("{s} · {s}", .{ saved, local });
                const note = ui.div(c).row().itemsCenter().gap(6).maxW(c.size.w * (if (compact) @as(f32, 0.22) else 0.3)).clip().tooltip(note_text, .{});
                const color = if (std.mem.startsWith(u8, saved, "保存失败")) ink.error_text else if (std.mem.endsWith(u8, saved, "已保存")) ink.accent else ink.selected;
                ui.access.describe(c, note.index, .{ .role = .static_text, .label = note_text, .target = ctl.target("studio", "persistence") });
                const lines = ui.div(c).gap(3);
                const disk = ui.div(c).row().itemsCenter().gap(6);
                ctl.led(c, color);
                ui.text(c, saved, ink.detail);
                disk.end();
                if (local.len != 0) ui.text(c, local, T.tint(ink.detail, if (drafts.conflicts > 0) ink.error_text else ink.selected));
                lines.end();
                note.end();
                if (T.iconTarget(c, "arrow.uturn.backward", "撤销", history.can_undo, ctl.target("studio", "undo"))) _ = try d.call(a, "undo", .{ .space = j.string(d.space) });
                if (T.iconTarget(c, "arrow.uturn.forward", "重做", history.can_redo, ctl.target("studio", "redo"))) _ = try d.call(a, "redo", .{ .space = j.string(d.space) });
            }
            if (d.zone == .space and d.mount.mounted()) {
                if (try d.mount.choose(d.session(), c, d.space)) |choice| switch (choice) {
                    .files => try d.files.show(c, d.fileScope()),
                    .view => |key| try d.switchView(c, key),
                };
            }
            if (button(c, "新窗口", .{ .target = ctl.target("studio", "newWindow"), .icon = if (compact) "" else "plus.rectangle.on.rectangle" })) {
                const next = try d.studio.add(if (d.zone == .space) d.space else "", d.active, null, null);
                if (next.active != 0 and next.active == d.active) {
                    next.play.t = d.play.t;
                    // A fresh view has no navigation trail to a different composition.
                    if (transport.currentAudio(d)) |stream| if (stream.id == next.active) transport.follow(next, stream);
                }
            }
        }
        if (previous_zone != d.zone) {
            c.changed = true;
            return;
        }
        if (chrome) T.groove(c);
        const content = ui.div(c).sizeFull().clip();
        defer content.end();
        if (d.files.open) {
            if (d.files.draw(c, d.fileScope())) |change| {
                if (change.key) |key| {
                    try d.switchView(c, key);
                } else {
                    d.mount.generation = null;
                    try d.pullView(c);
                }
                d.alert.set(change.warning);
                d.studio.notify(d);
                return;
            }
        }
        switch (d.zone) {
            .home => try home.draw(d, c),
            .plugins => if (try d.library.show(c, d.session(), d.space.len != 0)) |name| {
                const plugin = try a.dupe(u8, name);
                d.zoneTo(.space);
                try d.create(c, plugin, false);
            },
            .space => if (layout_failure) |err| {
                ctl.hint(c, "编辑界面暂不可用", if (d.frontend.problem.len != 0) d.frontend.problem else if (err == error.MissingService) "请到插件页检查界面及其所需服务。当前空间仍在运行。" else errors.describe(err));
            } else try render.draw(d, c),
        }
    }
    pub fn create(d: *Desk, c: *ui.Context, name: S, custom: bool) !void {
        if (custom) return d.dialog.prompt(.create, name, "初始参数 JSON", "{}");
        return d.createWith(c, name, null);
    }
    fn createWith(d: *Desk, c: *ui.Context, name: S, source: ?S) !void {
        const a = c.alloc();
        const args = try j.obj(a, .{ .space = j.string(d.space), .plugin = j.string(name) });
        var req = args;
        if (source) |src| {
            try req.object.put(a, "values", try std.json.parseFromSliceLeaky(j.V, a, src, .{}));
        }
        if (source == null) {
            try req.object.put(a, "autoConnect", .{ .bool = true });
            if (d.active != 0) try req.object.put(a, "current", j.int(d.active));
        }
        try d.submit(c, "create", req);
    }

    pub fn submit(d: *Desk, c: *ui.Context, op: S, args: j.V) !void {
        if (d.command.task != null) {
            d.alert.set("上一项修改仍在处理，请稍后再试。");
            return;
        }
        d.command_at = d.target_serial;
        try d.command.submit(d.session(), op, args, false);
        // A retry supersedes the last failure. Do this on dispatch so the
        // completion cannot dismiss an unrelated warning raised meanwhile.
        d.alert.clear();
        c.animationFrame();
    }

    fn collect(d: *Desk, c: *ui.Context) !void {
        const done = d.command.poll(c) orelse return;
        defer done.release();
        c.changed = true;
        d.studio.notify(d);
        const same = d.command_at == d.target_serial;
        const result = done.result catch |err| {
            if (same and eq(done.op, "view.resume") and err != error.MissingSpace) try d.enter(try j.str(done.args, "space"), 0);
            if (err == error.MissingConnection)
                d.alert.set(try c.alloc().print("请先准备能接到「{s}」的合成或素材", .{done.detail orelse "输入"}))
            else if (err != error.MissingSpace) d.alert.failure(c.alloc(), err, done.detail orelse "");
            return;
        };
        // Success belongs to the submitted target, never to a new window or a
        // selection made while validation was running.
        if (!same) return;
        if (eq(done.op, "env.import")) return home.open(d, c, try j.str(done.args, "environment"));
        if (eq(done.op, "open")) {
            const space = try j.str(result, "space");
            if (d.continue_editing) return d.submit(c, "view.resume", try j.obj(c.alloc(), .{ .space = j.string(space) }));
            return d.enter(space, 0);
        }
        if (eq(done.op, "view.resume")) return d.resumeViews(c, try j.str(done.args, "space"), result);
        if (d.zone != .space or !eq(d.space, j.str(done.args, "space") catch "")) return;
        if (eq(done.op, "job.start")) {
            if (d.editor) |*ed| ed.queued = true;
        } else if (eq(done.op, "transaction") and !(try j.field(result, "preview")).bool) {
            const ids = try j.field(result, "ids");
            if (ids.object.count() == 1) {
                d.filter.clear();
                try d.select(try j.id(ids.object.values()[0]));
                d.reveal_active = true;
            }
        } else if (eq(done.op, "create")) {
            d.filter.clear();
            try d.select(try j.id(try j.field(result, "id")));
            d.reveal_active = true;
        } else if (eq(done.op, "delete") and (j.number(j.get(done.args, "id") orelse .null) catch 0) == d.active) try d.select(0);
    }
    fn reportData(d: *Desk, a: j.A) !S {
        d.studio.enterUI();
        defer d.studio.leaveUI();
        const stats = if (transport.currentAudio(d)) |stream| stream.sound.stats() else d.play.last_audio;
        const selection = if (d.editor) |*ed| ed.selection.value else inspector.Selection{};
        const backdrops = try a.alloc(S, d.studio.windows.items.len);
        const windows = try a.alloc(struct { space: S, observer: S, viewId: S, id: i64, time: f64, depth: usize }, d.studio.windows.items.len);
        for (d.studio.windows.items, backdrops, windows) |desk, *value, *mounted| {
            value.* = @tagName(desk.backdrop);
            mounted.* = .{
                .space = desk.space,
                .observer = desk.mount.key.observer,
                .viewId = desk.mount.key.view_id,
                .id = desk.active,
                .time = desk.play.t,
                .depth = trail.history(desk).depth,
            };
        }
        return std.json.Stringify.valueAlloc(a, .{
            .services = front.stats,
            .zone = @tagName(d.zone),
            .route = d.route.text(),
            .properties = if (d.zone == .space and d.frontend.plan.has(.properties) and d.editor != null) d.editor.?.metrics else null,
            .layoutIssue = if (d.frontend.problem.len == 0 and d.frontend.plan.has(.properties) and d.editor != null) d.editor.?.form.problem() else d.frontend.problem,
            .space = d.space,
            .observer = d.mount.key.observer,
            .viewId = d.mount.key.view_id,
            .viewGeneration = d.mount.generation,
            .viewReads = d.mount.reads,
            .viewWrites = d.mount.writes,
            .menuReads = if (d.editor) |*ed| ed.panel.menu_reads else 0,
            .menuReused = if (d.editor) |*ed| ed.panel.menu_reused else 0,
            .id = d.active,
            .revision = d.currentRevision(),
            .time = d.play.t,
            .playbackSession = d.play.listening.text(),
            .playbackRole = @tagName(d.play.role),
            .firstPresentationNs = d.play.first_delay_ns,
            .depth = trail.history(d).depth,
            .reviewFrame = if (d.review) |review| review.frame else null,
            .view = d.view_key.text(),
            .framing = d.framing,
            .rulerSpan = d.ruler.span(),
            .rulerFirst = d.ruler.first,
            .selection = selection.keys,
            .selectionPath = selection.path,
            .windows = d.studio.windows.items.len,
            .windowViews = windows,
            .windowBackdrops = backdrops,
            .localEdits = d.draftSummary(),
            .sharedSources = d.usage.count,
            .packages = d.session().modules.packages.count(),
            .message = d.alert.text(),
            .callbacks = stats.callbacks,
            .underruns = stats.underruns,
            .peak = stats.peak,
            .audio = stats,
            .preparation = d.play.preparation.status(d, a),
            .device = try d.session().playback_hub.deviceReport(a),
        }, .{});
    }
    fn report(d: *Desk, a: j.A, io: std.Io) !void {
        // The queue and its stop counters are already frozen. A late
        // driver result belongs only to the independent device record.
        d.studio.enterUI();
        const service = d.session().playback_hub.device;
        const last = d.play.last_audio;
        d.studio.leaveUI();
        if (service != null and last.stopped_ns != null and last.callbacks == 0)
            if (last.device_generation) |generation| service.?.settleStart(generation);
        try std.Io.File.stdout().writeStreamingAll(io, try d.reportData(a));
        try std.Io.File.stdout().writeStreamingAll(io, "\n");
    }
};

fn initialTarget(session: *Session, space: S, id: i64) !i64 {
    if (id != 0) return id;
    const snapshot = session.borrow(space) orelse return error.MissingSpace;
    const comps = try j.field(snapshot.value, "comps");
    return if (comps.object.count() == 0) 0 else try j.id(try j.field(comps.object.values()[0], "id"));
}

fn prepareTarget(session: *Session, space: S, id: i64) ?S {
    if (id == 0) return null;
    const snapshot = session.borrow(space) orelse return null;
    const player = host.playback.players.select(null, session.modulesOf(space), snapshot.value, id, null) catch return null;
    session.playback_hub.prewarmDevice(session.io);
    return player;
}

pub fn run(init: std.process.Init, session: *Session, args: []const S, runtime: S) !void {
    const a = init.arena.allocator();
    var silent = false;
    var space: S = "";
    var id: i64 = 0;
    var env: S = "";
    var detail: ?S = null;
    var i: usize = 0;
    while (i < args.len) : (i += 1) {
        const arg = args[i];
        if (std.mem.startsWith(u8, arg, "--nanoui-") or eq(arg, "--studio") or std.mem.startsWith(u8, arg, "-psn_")) continue;
        if (eq(arg, "--silent")) {
            silent = true;
            continue;
        }
        i += 1;
        if (i == args.len) return error.MissingArgument;
        if (eq(arg, "--environment")) env = args[i] else if (eq(arg, "--id")) id = try j.id(j.int(try std.fmt.parseInt(i64, args[i], 10))) else if (eq(arg, "--install")) _ = try session.call(a, "install", try j.obj(a, .{ .path = j.string(args[i]) }), &detail) else return error.UnknownOption;
    }
    session.playback_hub.mute_output = silent;
    var initial: ?transport.Preparation.Ticket = null;
    if (env.len != 0) {
        space = try j.str(try session.call(a, "open", try j.obj(a, .{ .environment = j.string(env) }), &detail), "space");
        // A confirmed audible destination may prepare its output while
        // NanoUI starts. No target, no device. Selection rechecks availability
        // and reuses that same service even if the first open is in flight.
        // A new window creates a fresh cursor at zero, including when it
        // opens the first composition by default. Restore is a separate path.
        id = try initialTarget(session, space, id);
        if (prepareTarget(session, space, id)) |player|
            initial = transport.Preparation.request(session, a, space, id, 0, player);
    }
    const app = try nui.App.create(init, .{ .name = "Cutrans" });
    var studio = Studio{ .app = app, .session = session, .runtime = runtime, .silent = silent };
    defer session.gate = null;
    session.playback_hub.listener = .{ .ctx = &studio, .finished = Studio.finished };
    defer session.playback_hub.listener = null;
    var views: observation.Pool = undefined;
    try views.start(session.io, app.flags.snapshot != null);
    defer views.stop();
    studio.observations = &views;
    defer {
        studio.enterUI();
        defer studio.leaveUI();
        studio.release();
    }
    defer app.destroy();
    session.gate = &studio.gate;
    // newWindow can draw synchronously. Start accepting commands before it
    // calls any GUI provider. The gate protects initial view registration
    // and is released by the service dispatcher while plugin code runs.
    studio.enterUI();
    const desktop = host.attach_ipc.Desktop.init(std.heap.page_allocator, session.home, &studio, Studio.dispatch, Studio.disconnect) catch |err| {
        studio.leaveUI();
        return err;
    };
    defer desktop.deinit();
    studio.endpoint = desktop;
    defer studio.endpoint = null;
    const d = blk: {
        // Release the gate before any error can join the IPC workers.
        defer studio.leaveUI();
        break :blk try studio.add(space, id, null, initial);
    };
    // Changes made during the first frame leave a coalesced notification
    // readable until the window exists and can receive a redraw.
    const watch = try nui.fdwatch.readable(desktop.fd(), &studio, Studio.ready);
    defer watch.cancel();
    if (app.flags.hidden and app.flags.snapshot == null) {
        const surface = d.window.?.surface orelse return error.NoNativeSurface;
        surface.frame();
        surface.frame();
        if (surface.ctx.nodes.items.len == 0) return error.EmptyWindow;
    } else try app.run();
    if (app.flags.hidden) try d.report(a, init.io);
}
