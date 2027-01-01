//! Mount the provider’s component tree. A target or route change ends this pass.
const std = @import("std");
const nui = @import("nanoui");
const ui = nui.ui;
const host = @import("session");
const j = host.j;
const inspector = @import("inspector");
const T = inspector.theme;
const S = j.S;
const ctl = @import("../controls.zig");
const errors = @import("../errors.zig");
const button = ctl.button;
const eq = j.eq;
const front = @import("../frontends.zig");
const Route = front.Route;
const Desk = @import("../studio.zig").Desk;
const trail = @import("trail.zig");
const monitor = @import("monitor.zig");
const transport = @import("transport.zig");
const outline = @import("outline.zig");
const home = @import("../home/start.zig");

pub fn draw(d: *Desk, c: *ui.Context) !void {
    const a = c.alloc();
    const plan = &d.frontend.plan;
    const mods = try j.list(try d.plugins().list(a));
    const snap = (try d.snapshot()).value;
    if (d.active != 0 and j.get(try j.field(snap, "comps"), try j.key(a, d.active)) == null) try d.select(0);
    if (d.active != d.frontend.key.?.id) {
        c.changed = true;
        return;
    }
    if (plan.has(.outline)) {
        if (d.usage.open and (d.usage.revision != d.currentRevision() or d.usage.providers != d.session().library.changes))
            d.alert.set("作品或插件已改变，请重新核对来源和位置。");
        try d.usage.refresh(c, d.session(), d.space, d.active, d.currentRevision());
    }
    if (d.usage.open) {
        const choice = try d.usage.dialog(c, snap, d.session(), d.space);
        if (choice != .wait) {
            d.usage.close();
            c.changed = true;
            switch (choice) {
                .insert => |args| try d.submit(c, "transaction", args),
                .copy => |edge| {
                    const src = try j.comp(a, snap, edge.from);
                    try d.submit(c, "create", try j.obj(a, .{
                        .space = j.string(d.space),
                        .revision = j.int(d.usage.revision),
                        .plugin = try j.field(src, "plugin"),
                        .rebind = try edge.args(a),
                    }));
                },
                .original, .edit => |edge| {
                    const id = if (choice == .original) edge.from else edge.id;
                    if (choice == .original and d.active != id) {
                        const paths = try d.usage.paths(a, edge.from);
                        if (paths.len != 0) return trail.followSource(d, c, .{ .id = id, .revision = @intCast(d.usage.revision), .paths = paths });
                    }
                    try d.select(id);
                    d.reveal_active = true;
                    d.pauseViews();
                    d.route = d.frontend.plan.edit_route;
                    if (choice == .edit) {
                        if (std.mem.findLast(u8, edge.path, "/@")) |slash| {
                            const tail = edge.path[slash + 2 ..];
                            const end = std.mem.findScalar(u8, tail, '/') orelse tail.len;
                            const ed = &d.editor.?;
                            try ed.selection.set(.{ .path = edge.path[0..slash], .keys = &.{tail[0..end]} });
                            ed.panel.reveal_selection = true;
                            ed.panel.initial_selection_handled = true;
                        }
                    }
                },
                else => {},
            }
            return;
        }
    }
    // The workspace keeps its place behind the chooser. A new composition
    // appears exactly where the last one was being edited.
    if (try d.creating.draw(c, d.plugins(), mods)) |choice| return d.create(c, choice.plugin, choice.custom);
    if (!d.trail.busy() and !d.usage.open and !d.trail.choosing() and !d.creating.open and c.shortcut(.{ .key = 'n', .cmd = true })) d.creating.show(c);
    if (d.trail.busy()) {
        // A slow locator may be abandoned by going straight to another
        // composition. Keep the provider's outline in its usual place.
        if (plan.has(.outline) and try renderNode(d, c, &plan.root.?, mods, d.active, d.currentRevision())) {
            c.changed = true;
            return;
        }
        trail.waiting(d, c);
        return;
    }
    if (try trail.handleChoice(d, c)) return;
    if (d.editor) |*ed| {
        ed.staged = "";
        ed.dialogs = &d.dialog;
    }
    const active = d.active;
    const revision = d.currentRevision();
    // Sample the clock once for this view, independent of the order
    // in which the reader, scrubber and transport were declared.
    if (active != 0) try transport.advance(d, c, mods);
    _ = try renderNode(d, c, &plan.root.?, mods, active, revision);
    if (d.editor) |*ed| {
        if (ed.enlarge_len != 0) {
            if (!plan.has(.monitor)) d.route = plan.open_route;
            d.view_key.set(ed.enlarge[0..ed.enlarge_len]);
            ed.enlarge_len = 0;
            d.stage.cancel();
            c.changed = true;
        }
        if (ed.follow) |source| {
            ed.follow = null;
            try trail.followSource(d, c, source);
            c.changed = true;
        }
    }
}

// A true result ends this layout pass. A new route or target may have
// removed the remaining controls, so never dispatch their pending inputs.
fn renderNode(d: *Desk, c: *ui.Context, n: *const front.Node, mods: []const j.V, active: i64, revision: i64) anyerror!bool {
    const ink = T.palette(c);
    const a = c.alloc();
    if (d.trail.busy() and n.kind != .outline and n.kind != .row and n.kind != .column) {
        // Preserve layout without mounting stale controls for the old target.
        const placeholder = ui.div(c);
        _ = if (n.width) |w| placeholder.w(w) else placeholder.wFull();
        _ = if (n.height) |h| placeholder.h(h) else placeholder.hFull();
        placeholder.end();
        return false;
    }
    switch (n.kind) {
        .button => {
            const slash = std.mem.findScalar(u8, n.key, '/');
            const command = j.get(n.data, "command");
            var started = false;
            const hit = button(c, n.text, .{
                .identity = if (command != null) c.print("{d}/{d}/{s}", .{ d.target_serial, d.frontend.generation, n.key }) else n.key,
                .started = &started,
                .target = .{ .id = n.key, .scope = if (slash) |i| n.key[0..i] else "workspace", .action = if (slash) |i| n.key[i + 1 ..] else n.key },
                .width = n.width,
                .icon = n.icon,
                .selected = n.selected,
                .primary = n.primary,
                .tab = j.get(n.data, "to") != null,
                .badge = if (n.badge) try waiting(d, a) else 0,
            });
            if (started) d.press = .{ .serial = d.target_serial, .layout = d.frontend.generation, .revision = revision };
            if (!hit) return false;
            if (command) |cmd| {
                const base = if (c.input.released and d.press != null) d.press.?.revision else revision;
                if (c.input.released and d.press != null and (d.press.?.serial != d.target_serial or d.press.?.layout != d.frontend.generation)) return true;
                var args = try j.clone(a, j.get(cmd, "args") orelse j.empty);
                front.resolve(&args, active, base);
                try args.object.put(a, "space", j.string(d.space));
                try d.submit(c, try j.str(cmd, "op"), args);
            } else {
                if (j.get(n.data, "to")) |dest| {
                    if (eq(try j.text(dest), d.route.text())) return false;
                    d.route = try Route.from(try j.text(dest));
                } else d.frontend.event = try Route.from(try j.str(n.data, "event"));
                d.frontend.key = null;
                d.pauseViews();
                d.alert.clear();
            }
            c.changed = true;
            return true;
        },
        .history => {
            const top = trail.history(d);
            if (top.depth == 0) return false;
            return trail.backBar(d, c, (try d.snapshot()).value, top);
        },
        .outline => {
            try outline.draw(d, c, n.width orelse 220);
            return d.active != active;
        },
        .label => {
            if (n.width == null and n.height == null) {
                ui.text(c, n.text, ink.title);
                return false;
            }
        },
        .spacer => if (n.width == null and n.height == null) {
            ui.spacer(c);
            return false;
        },
        else => {},
    }
    const box = ui.div(c).clip();
    defer box.end();
    _ = if (n.width) |w| box.w(w) else box.wFull();
    _ = if (n.height) |h| box.h(h) else box.hFull();
    switch (n.kind) {
        .row, .column => {
            if (n.kind == .row) _ = box.row();
            if (n.chrome) _ = T.chrome(box).itemsCenter().px(10);
            if (n.padding != 0) _ = box.p(n.padding);
            _ = box.gap(n.gap);
            for (n.children) |*child| if (try renderNode(d, c, child, mods, active, revision)) return true;
        },
        .label => ui.text(c, n.text, ink.title),
        .spacer => {},
        .surface => try d.surfaces.show(c, d.session(), d.space, active, revision, n.data, &d.studio.next_observer),
        .jobList => try d.tasks.show(c, d.session(), d.space),
        .collection => if (try d.organize.show(c, d.session(), d.space, active)) |id| {
            try d.select(id);
            d.reveal_active = true;
            d.route = d.frontend.plan.open_route;
            c.changed = true;
            return true;
        },
        .empty => try start_here(d, c, mods),
        .sourceText => if (active != 0) try d.cut.show(c, d.session(), d.space, active),
        .properties => if (d.editor) |*ed| {
            ed.workspace_generation = d.frontend.generation;
            ed.layout_override = j.get(n.data, "layout");
            defer ed.layout_override = null;
            ed.t = d.play.t;
            ed.shared = d.mount.key;
            defer ed.shared = null;
            ed.view(c);
        },
        .ruler => if (active != 0) {
            if (d.ruler.show(c, d.play.t, d.play.playing, n.follow_monitor and d.frontend.plan.has(.monitor))) |t| {
                try transport.move(d, t);
                c.changed = true;
            }
        },
        .transport => if (active != 0) {
            c.node(box.index).layout_dependent = true;
            const width = if (c.rects.get(c.node(box.index).id)) |r| r.w else c.size.w;
            try transport.draw(d, c, mods, width, n.show_range);
        },
        .monitor => if (active != 0) {
            // A GUI may put its scale before the monitor. Rebuild once
            // after a new placement so the node order has no effect.
            const previous = d.ruler.monitor;
            d.ruler.monitor = null;
            defer if (!std.meta.eql(previous, d.ruler.monitor)) {
                c.changed = true;
            };
            c.node(box.index).layout_dependent = true;
            _ = box.bg(ink.dark);
            const width = if (c.rects.get(c.node(box.index).id)) |r| r.w else c.size.w;
            monitor.draw(d, c, mods, width) catch |err| {
                d.play.preparing = false;
                ctl.hint(c, "暂时没有画面", errors.message(a, err, if (d.stage.reason().len != 0) d.stage.reason() else d.session().reason(d.space)));
            };
        },
        else => unreachable,
    }
    return d.active != active;
}

fn waiting(d: *Desk, a: j.A) !usize {
    var detail: ?S = null;
    const reply = try d.session().call(a, "job.list", try j.obj(a, .{ .space = j.string(d.space) }), &detail);
    var n: usize = 0;
    for (try j.list(try j.field(reply, "jobs"))) |job| {
        const state = try j.str(job, "status");
        if (eq(state, "running") or eq(state, "queued") or eq(state, "ready")) n += 1;
    }
    return n;
}

fn start_here(d: *Desk, c: *ui.Context, mods: []const j.V) !void {
    const ink = T.palette(c);
    const box = ui.div(c).sizeFull().center().gap(14).p(20);
    defer box.end();
    const empty = (try j.field((try d.snapshot()).value, "comps")).object.count() == 0;
    const available = for (mods) |m| {
        if (j.get(m, "schema") != null) break true;
    } else false;
    ctl.tile(c, if (!available) "shippingbox" else "square.stack.3d.up", 58, false);
    ui.text(c, if (!available) "先安装创作插件" else if (empty) "从第一份合成开始" else "选择一份合成", ink.title);
    ui.text(c, if (!available) "画面、声音和剪辑都由插件提供。请先从仓库或本地安装插件。" else if (empty) "画一幅画、配一段音、剪一条片子，都从新建合成开始。" else "从左侧打开，或新建一份。", ink.body);
    if (!available) {
        if (button(c, "管理插件", .{ .target = ctl.target("studio", "getAuthoring") })) return d.zoneTo(.plugins);
        if (button(c, "安装出厂插件", .{ .primary = true, .icon = "shippingbox", .target = ctl.target("studio", "installFactory") })) try home.factory(d, c);
    } else if (button(c, "新建合成", .{ .primary = true, .icon = "plus", .target = ctl.target("start", "create") })) d.creating.show(c);
}
