//! Keep pending navigation and parked controls local to the window. Session owns the path.
const std = @import("std");
const nui = @import("nanoui");
const ui = nui.ui;
const host = @import("session");
const j = host.j;
const inspector = @import("inspector");
const T = inspector.theme;
const Editor = @import("../editor.zig").Editor;
const nav = @import("navigation.zig");
const observation = @import("../observation.zig");
const Session = host.Session;
const ctl = @import("../controls.zig");
const errors = @import("../errors.zig");
const button = ctl.button;
const eq = j.eq;
const front = @import("../frontends.zig");
const Route = front.Route;
const History = @FieldType(Session, "navigation").Top;
const Desk = @import("../studio.zig").Desk;
const transport = @import("transport.zig");

/// Optional window-local controls for a still-mounted visit. The session
/// owns the return path, selection, framing and time even without a window.
const Bookmark = struct {
    editor: Editor,
    route: Route,
    generation: u64,
};

pub const State = struct {
    parked: std.ArrayList(Bookmark) = .empty,
    choices: ?nav.Dialog = null,
    navigation: observation.Lane = .{},
    destination: ?Editor = null,
    pending_step: nav.Step = undefined,
    pending_depth: usize = 0,

    pub fn busy(self: *const State) bool {
        return self.navigation.task != null;
    }

    pub fn choosing(self: *const State) bool {
        return self.choices != null;
    }
};

pub fn reset(d: *Desk) void {
    clearChoices(d);
    // Only a committed change of target clears the named view's history.
    // Detaching, or losing a race to a peer, must leave it intact.
    cancelNavigation(d, true);
    releaseParked(d);
}

pub fn reconcile(d: *Desk) void {
    // nav.clear intentionally leaves the shared fields and generation alone.
    if (d.trail.parked.items.len != 0 and !hasParent(d, history(d))) releaseParked(d);
}

fn releaseParked(d: *Desk) void {
    for (d.trail.parked.items) |*saved| saved.editor.deinit();
    d.trail.parked.deinit(std.heap.c_allocator);
    d.trail.parked = .empty;
}

fn clearChoices(d: *Desk) void {
    if (d.trail.choices) |*choices| choices.deinit();
    d.trail.choices = null;
}

fn choose(d: *Desk, dialog: nav.Dialog) void {
    transport.stop(d);
    d.pauseViews();
    d.play.t = dialog.step.t;
    d.trail.choices = dialog;
    d.alert.clear();
}

pub fn followSource(d: *Desk, c: *ui.Context, source: inspector.Source) !void {
    const comp = try j.comp(c.alloc(), (try d.snapshot()).value, source.id);
    const manifest = d.plugins().manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
    const format = d.plugins().format(try j.str(manifest, "projection")) orelse return error.UnknownFormat;
    const present = j.str(format, "present") catch "opaque";
    var position = try viewPosition(d, c.alloc());
    if (d.frontend.plan.bindings.transport != null and !position.object.contains("signal")) {
        try position.object.put(c.alloc(), "signal", j.string(if (eq(present, "audio") or eq(d.editor.?.presentation, "audio")) "audio" else "image"));
    }
    var step = nav.Step{
        .source = source.id,
        .revision = @intCast(source.revision),
        .t = d.play.t,
        .position = position,
    };
    if (source.paths.len == 0) return error.MissingField;
    if (source.paths.len > 1) return choose(d, try nav.Dialog.init(step, d.frontend.plan.bindings.cursor(), source.paths, &.{}, c));
    step.path = source.paths[0];
    try navigate(d, c, step);
}

fn viewPosition(d: *Desk, a: j.A) !j.V {
    const record = d.session().views.get(d.space, d.mount.key.observer, d.mount.key.view_id) orelse return error.MissingView;
    var pos = try j.clone(a, record.position);
    if (d.frontend.plan.bindings.cursor()) |key| try pos.object.put(a, key, .{ .float = d.play.t });
    return pos;
}

fn navigate(d: *Desk, c: *ui.Context, step: nav.Step) !void {
    const a = c.alloc();
    if (d.trail.busy()) return;
    if (step.generation != null and d.mount.generation != step.generation) return error.StaleView;
    // Include a row or cursor change from this very input event in the
    // parked parent, without overriding a newer update from a peer.
    if (!try d.mount.push(d.session(), a, d.space, d.sharedState())) return error.StaleView;
    const top = history(d);
    // Reserve everything before Session commits its end of the move.
    var destination: ?Editor = null;
    defer if (destination) |*ed| ed.deinit();
    const generation = d.mount.generation orelse return error.StaleView;
    var args = try j.obj(a, .{
        .space = j.string(d.space),
        .observer = j.string(d.mount.key.observer),
        .viewId = j.string(d.mount.key.view_id),
        ._viewGeneration = j.int(@intCast(generation)),
        .revision = j.int(step.revision),
        .request = try step.request(a),
    });
    if (step.source) |id| {
        try d.trail.parked.ensureUnusedCapacity(std.heap.c_allocator, 1);
        destination = try Editor.init(d.session(), d.space, id);
        try args.object.put(a, "id", j.int(d.active));
        try args.object.put(a, "path", j.string(step.path));
    } else {
        if (top.depth == 0) return error.NoNavigation;
        if (!hasParent(d, top)) destination = try Editor.init(d.session(), d.space, top.parent);
    }
    if (destination) |*ed| ed.embedded = true;
    const op: j.S = if (step.source != null) "nav.enter" else "nav.back";
    transport.stop(d);
    d.pauseViews();
    try d.trail.navigation.submit(d.session(), op, args, false);
    d.trail.pending_step = step;
    d.trail.pending_step.generation = generation;
    d.trail.pending_step.position = j.get(try j.field(d.trail.navigation.task.?.args, "request"), "position") orelse j.empty;
    d.trail.pending_depth = top.depth;
    // The original path can be a slice of a frame or a closing dialog.
    // The request owns an independent deep copy until poll/cancel.
    d.trail.pending_step.path = j.str(d.trail.navigation.task.?.args, "path") catch "";
    d.trail.destination = destination;
    destination = null;
    c.animationFrame();
}

pub fn history(d: *Desk) History {
    if (!d.mount.mounted()) return .{};
    return d.session().navigation.topFor(.{
        .space = d.space,
        .observer = d.mount.key.observer,
        .view_id = d.mount.key.view_id,
        .shared = true,
    });
}

fn hasParent(d: *Desk, top: History) bool {
    const items = d.trail.parked.items;
    if (items.len == 0) return false;
    const last = &items[items.len - 1];
    return last.generation == top.parent_generation and last.editor.id == top.parent;
}

pub fn cancelNavigation(d: *Desk, detaching: bool) void {
    if (!d.trail.busy()) return;
    // The worker may have published before its completion notification.
    if (!detaching and history(d).depth != d.trail.pending_depth) return;
    d.trail.navigation.cancel();
    if (d.trail.destination) |*child| child.deinit();
    d.trail.destination = null;
}

pub fn pollNavigation(d: *Desk, c: *ui.Context) !void {
    const done = d.trail.navigation.poll(c) orelse return;
    defer done.release();
    const a = c.alloc();
    const step = d.trail.pending_step;
    var destination = d.trail.destination;
    d.trail.destination = null;
    defer if (destination) |*ed| ed.deinit();
    c.changed = true;
    const result = done.result catch |err| {
        if (err == error.NoLocation and step.source != null and !step.open_only)
            return choose(d, try nav.Dialog.init(step, d.frontend.plan.bindings.cursor(), &.{}, &.{}, c));
        d.alert.set(switch (err) {
            error.NoLocation => "当前位置无法同步，请直接返回上级原位。",
            error.MissingComposition => "合成已移除，可撤销移除或从侧栏选择其他合成。",
            error.StaleRevision, error.StaleInput, error.StaleNavigation, error.StaleView => "定位依据已变化，请重新定位。",
            error.StaleReference => "上级引用已改变，只能返回原位。",
            else => errors.message(a, err, done.detail orelse ""),
        });
        return;
    };
    if (j.get(result, "ambiguous") != null)
        return choose(d, try nav.Dialog.init(step, d.frontend.plan.bindings.cursor(), &.{}, try j.list(try j.field(result, "positions")), c));

    // A peer may already have moved again after the worker published.
    const active = result.object.get("id").?.integer;
    const record = d.session().views.get(d.space, d.mount.key.observer, d.mount.key.view_id) orelse return error.MissingView;
    if (active != record.id) return;
    transport.stop(d);
    d.pauseViews();
    d.alert.clear();
    d.target_serial +%= 1;
    if (step.source != null) {
        d.editor.?.suspendForSource();
        d.trail.parked.appendAssumeCapacity(.{
            .editor = d.editor.?,
            .route = d.route,
            .generation = d.mount.generation.?,
        });
        d.editor = destination.?;
        destination = null;
        d.editor.?.selectMember(result) catch |err| d.status(c, err);
        d.route = d.frontend.plan.open_route;
    } else {
        d.editor.?.deinit();
        if (destination) |next| {
            d.editor = next;
            destination = null;
            d.route = d.frontend.plan.open_route;
        } else {
            const saved = d.trail.parked.pop().?;
            d.editor = saved.editor;
            d.route = saved.route;
        }
        if (!result.object.get("linked").?.bool) d.alert.set("上级引用已改变，已回到原位。");
    }
    d.resetOutput();
    d.active = active;
    std.debug.assert(d.editor.?.id == d.active);
    d.play.t = 0;
    d.ruler = .{};
    d.views_open = false;
    d.play.seek.clear();
    d.stage.invalidate();
    d.reveal_active = true;
}

pub fn backBar(d: *Desk, c: *ui.Context, snap: j.V, saved: History) !bool {
    const ink = T.palette(c);
    const bar = ui.div(c).wFull().h(39).row().px(12).itemsCenter().gap(10).bg(ink.page).clip();
    defer bar.end();
    const parent = j.comp(c.alloc(), snap, saved.parent) catch |err| switch (err) {
        error.MissingComposition => {
            ui.text(c, "上级合成已移除，可撤销移除或从侧栏选择其他合成。", ink.detail);
            return false;
        },
        else => return err,
    };
    const title = try j.str(parent, "title");
    const restore = button(c, title, .{ .width = @min(220, c.size.w * 0.22), .icon = "chevron.left", .target = ctl.target("stage", "back") });
    const sync = saved.mapped and button(c, "同步返回", .{ .icon = "clock", .target = ctl.target("stage", "syncBack") });
    ui.text(c, if (saved.mapped) "同步返回会跟随当前位置" else "仅打开来源，返回时恢复原位", ink.detail);
    if (!restore and !sync) return false;
    c.changed = true;
    try navigate(d, c, .{ .sync = sync, .revision = d.currentRevision(), .t = d.play.t, .position = try viewPosition(d, c.alloc()) });
    return true;
}

pub fn waiting(d: *Desk, c: *ui.Context) void {
    const ink = T.palette(c);
    const wait = ui.div(c).fixed().offset((c.size.w - 200) / 2, (c.size.h - 96) / 2).size(200, 96).layer(1).occlude().center().gap(12);
    defer wait.end();
    ui.text(c, if (d.trail.pending_step.source != null) "正在定位来源…" else "正在定位上级…", ink.detail);
    if (button(c, "取消定位", .{ .target = ctl.target("navigation", "cancel") }) or
        c.input.key == .escape or c.shortcut(.{ .key = ui.Shortcut.escape }))
    {
        cancelNavigation(d, false);
        c.changed = true;
    }
}

pub fn handleChoice(d: *Desk, c: *ui.Context) !bool {
    if (d.trail.choices) |*choices| {
        const answer = try choices.show(c);
        if (answer != .idle) {
            clearChoices(d);
            c.changed = true;
            if (answer == .go) try navigate(d, c, answer.go);
            return true;
        }
    }
    return false;
}
