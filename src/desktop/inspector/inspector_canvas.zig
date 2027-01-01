//! A view is identified by the observer, its place in the layout and the
//! complete editor id. Two copies of one editor never share a pressed object.
const std = @import("std");
const host = @import("session");
const Layout = @import("../workspace/layout.zig").Layout;
const j = host.j;
const ui = @import("nanoui").ui;
const Canvas = @import("../canvas.zig").Canvas;
const Args = @import("../canvas.zig").Args;
const inspector = @import("inspector");
const errors = @import("../errors.zig");
const Picker = @import("inspector_picker.zig").Picker;
const Selection = @import("inspector_settings.zig").Selection;
const Target = inspector.Canvas.Target;

pub const Active = @import("../workspace/desk_views.zig").Address;

const Surface = struct {
    canvas: Canvas = .{},
    view_id: j.S,
    shown: bool = false,
    actor: j.S = "",
    attached: ?*host.Session = null,

    visible: bool = false,
    nested: bool = false,
    followed: ?u64 = null,
    // A press can change framing alone. Compare the original key only on
    // successful release so that a pan cannot collapse a multiple selection.
    pressed_key: std.ArrayList(u8) = .empty,

    fn unmount(self: *Surface) void {
        self.canvas.deinit();
        if (self.attached) |session| session.disconnect(self.actor);
        self.attached = null;
    }

    fn attach(self: *Surface, frame: *Frame, a: j.A, key: Active) !void {
        if (self.actor.len == 0) self.actor = try frame.owner.print("inspector-{s}-{s}", .{ frame.observer, self.view_id });
        if (self.attached != null and frame.session.views.attached(.{ .space = frame.space, .observer = key.observer, .view_id = key.view_id, .actor = self.actor })) return;
        self.unmount();
        var detail: ?j.S = null;
        _ = try frame.session.call(a, "view.attach", try j.obj(a, .{ .space = j.string(frame.space), .observer = j.string(key.observer), .viewId = j.string(key.view_id), ._client = j.string(self.actor) }), &detail);
        self.attached = frame.session;
    }
};

const Focus = struct { editor: j.S, field: j.S, path: j.S };

pub const Views = struct {
    surfaces: std.AutoHashMapUnmanaged(u64, *Surface) = .empty,
    /// Entry hint for this inspector's own canvases, not a live binding.
    initial_selection: ?j.S = null,

    pub fn cancel(self: *Views) void {
        var it = self.surfaces.valueIterator();
        while (it.next()) |slot| slot.*.canvas.cancel();
    }

    pub fn deinit(self: *Views) void {
        var it = self.surfaces.valueIterator();
        while (it.next()) |slot| slot.*.unmount();
    }

    // A later canvas callback can consume the next pointer sample or release
    // the gesture, so Panel must read a frame-owned snapshot.
    pub fn previewValues(self: *Views, a: j.A) !?j.V {
        var it = self.surfaces.valueIterator();
        while (it.next()) |slot| {
            if (!slot.*.nested and slot.*.canvas.active()) return slot.*.canvas.previewValues(a);
        }
        return null;
    }

    pub fn previewStamp(self: *Views) u64 {
        var it = self.surfaces.valueIterator();
        while (it.next()) |slot| {
            if (!slot.*.nested and slot.*.canvas.active()) return slot.*.canvas.stamp;
        }
        return 0;
    }

    pub fn endFrame(self: *Views) void {
        var it = self.surfaces.valueIterator();
        while (it.next()) |slot| {
            const surface = slot.*;
            // Session keeps the view settings. A scrolled-out or collapsed
            // canvas no longer needs its pixel buffer or pending stroke.
            if (!surface.shown and surface.visible) surface.unmount();
            surface.visible = surface.shown;
            surface.shown = false;
        }
    }

    pub fn presented(self: *Views, c: *ui.Context) void {
        var it = self.surfaces.valueIterator();
        while (it.next()) |slot| if (slot.*.visible) slot.*.canvas.presented(c);
    }

    fn get(self: *Views, a: j.A, key: u64) !*Surface {
        if (self.surfaces.get(key)) |existing| return existing;
        const next = try a.create(Surface);
        next.* = .{ .view_id = try a.print("canvas-{x}", .{key}) };
        try self.surfaces.put(a, key, next);
        return next;
    }
};

pub const Binding = struct {
    layout: *Layout,
    canvas: *Canvas,
    args: Args,

    pub fn view(self: Binding, a: j.A, settings: ?j.V) !j.V {
        self.layout.coordinate();
        defer self.layout.resumeLayout();
        return j.clone(a, try j.field(try self.canvas.view(a, self.args, settings), "settings"));
    }
};

pub const Frame = struct {
    layout: *Layout,
    views: *Views,
    selection: *const Selection,
    picked: ?inspector.Selection = null,
    primary: ?Focus = null,
    ambiguous: bool = false,
    owner: j.A,
    session: *host.Session,
    space: j.S,
    observer: j.S,
    id: i64,
    revision: i64,
    t: f64,
    active_view: ?Active = null,
    shared: ?Active = null,
    why: j.S = "",

    pub fn slot(self: *Frame) inspector.Canvas {
        return .{ .ptr = self, .resolve = resolve, .draw = draw, .explain = explain };
    }

    // A position only declares a role. Never make the layout package depend
    // on the editor that happens to implement that role in this workspace.
    fn resolve(ptr: *anyopaque, a: j.A, fixed: j.S, role: j.S, target: ?Target) !?inspector.Canvas.Provider {
        const self: *Frame = @ptrCast(@alignCast(ptr));
        const modules = &self.layout.modules;
        const name = if (fixed.len != 0) fixed else blk: {
            const comp = try j.comp(a, self.layout.pinned.value, if (target) |t| t.id else self.id);
            const choices = try modules.selectEditors(a, try j.str(comp, "plugin"), .{ .slot = role });
            if (choices.array.items.len == 0) return null;
            break :blk choices.array.items[0].string;
        };
        const spec = Picker.spec(modules, name) orelse return null;
        // Resolve the whole form before drawing. Two independent placements
        // cannot both own the inspector selection, even if one is offscreen.
        if (target == null) if (j.get(spec, "focus")) |field| {
            if (self.primary != null) self.ambiguous = true;
            const fields = try j.field(try j.field(spec, "schema"), "fields");
            self.primary = .{ .editor = name, .field = field.string, .path = try j.str(try j.field(fields, field.string), "target") };
        };
        return .{
            .editor = name,
            .target = target,
            .standalone = !(j.get(spec, "embeddedOnly") orelse j.V{ .bool = false }).bool,
        };
    }

    fn explain(ptr: *anyopaque, c: *ui.Context, err: anyerror) j.S {
        const self: *Frame = @ptrCast(@alignCast(ptr));
        return errors.message(c.alloc(), err, self.why);
    }

    fn draw(ptr: *anyopaque, c: *ui.Context, editor: j.S, _: f32, _: f32, target: ?Target, placement: j.S) !void {
        const self: *Frame = @ptrCast(@alignCast(ptr));
        _ = try self.mount(c, editor, target, placement);
    }

    // Canvas measures its actual parent rectangle and scales logical points
    // to drawing pixels. This also works inside a resizable, nested row.
    pub fn show(self: *Frame, c: *ui.Context, editor: j.S) !Binding {
        return self.mount(c, editor, null, null);
    }

    /// Bind only a declared local selection. Route all key validation,
    /// dependent-field resets and view-only updates through the session.
    fn follow(self: *Frame, a: j.A, surface: *Surface, args: Args, focus: Focus) !void {
        if (surface.canvas.active() or surface.followed == self.selection.generation) return;
        const picked = self.selection.value;
        if (j.eq(picked.path, focus.path) and picked.keys.len <= 1) {
            const gestures = &self.session.gestures;
            const current = try surface.canvas.readSettings(a, args);
            const key = if (picked.keys.len == 1) picked.keys[0] else "";
            if (!j.eq(key, try j.str(current, focus.field))) {
                var keys = try std.json.Array.initCapacity(a, picked.keys.len);
                if (picked.keys.len == 1) keys.appendAssumeCapacity(j.string(key));
                try gestures.followSelection(self.session, a, .{
                    .space = self.space,
                    .observer = self.observer,
                    .view_id = surface.view_id,
                }, .{ .id = self.id, .selection_path = picked.path, .selection = .{ .array = keys } });
                surface.canvas.cancel();
                surface.canvas.invalidate();
            }
        }
        surface.followed = self.selection.generation;
    }

    fn mount(self: *Frame, c: *ui.Context, editor: j.S, target: ?Target, placement: ?j.S) !Binding {
        self.layout.coordinate();
        defer self.layout.resumeLayout();
        // The same input can appear twice in a parent. Keep its two views
        // separate even if both happen to use the same provider.
        ui.key(c, if (target) |t| c.print("{s}:{s}:{d}", .{ editor, t.path, t.id }) else editor);
        const region = ui.div(c).sizeFull().clip();
        defer region.end();
        const key = c.node(region.index).id;
        const mounting = !self.views.surfaces.contains(key);
        const surface = try self.views.get(self.owner, key);
        const declaration = Picker.spec(&self.layout.modules, editor) orelse return error.MissingEditor;
        const linked = target == null and self.shared != null and (placement == null or j.get(declaration, "bindings") != null);
        if (linked) {
            const address = self.shared.?;
            try surface.attach(self, c.alloc(), address);
        } else if (surface.attached != null) surface.unmount();
        if (mounting and !linked and target == null) if (self.views.initial_selection) |path| {
            try self.session.gestures.focusMember(self.session, c.alloc(), self.space, self.observer, surface.view_id, self.id, editor, path);
        };
        surface.shown = true;
        surface.nested = target != null;
        const args: Args = .{
            .session = self.session,
            .preview_fields = !surface.nested,
            .space = self.space,
            .id = if (target) |t| t.id else self.id,
            .revision = self.revision,
            .observer = if (linked) self.shared.?.observer else self.observer,
            .view_id = if (linked) self.shared.?.view_id else surface.view_id,
            .actor = if (linked) surface.actor else "",
            .shared = linked,
            .editor = editor,
            .surface = c.print("surface/{d}/{d}/{s}/{s}{s}", .{
                self.id, if (target) |t| t.id else self.id, editor, placement orelse "standalone", if (target) |t| t.path else "",
            }),
            .t = if (target) |t| switch (t.locate) {
                .identity => self.t,
                .origin => 0,
                .custom, .unknown => unreachable, // navigation prompt instead of a surface
            } else self.t,
        };
        errdefer self.why = surface.canvas.reason();
        const primary = if (!linked and target == null and placement != null and !self.ambiguous and
            self.primary != null and j.eq(self.primary.?.editor, editor)) self.primary else null;
        if (primary) |focus| {
            try self.follow(c.alloc(), surface, args, focus);
            if (c.input.pressed and !surface.canvas.active()) if (c.rects.get(key)) |r| {
                if (r.contains(c.input.mouse)) {
                    const before = try surface.canvas.readSettings(c.alloc(), args);
                    surface.pressed_key.clearRetainingCapacity();
                    try surface.pressed_key.appendSlice(self.owner, try j.str(before, focus.field));
                }
            };
        }
        defer if (!surface.canvas.active()) surface.pressed_key.clearRetainingCapacity();
        try surface.canvas.show(c, args);
        if (primary) |focus| {
            if (surface.canvas.committed and surface.followed == self.selection.generation) {
                const after = try surface.canvas.readSettings(c.alloc(), args);
                const selected = try j.str(after, focus.field);
                if (!j.eq(selected, surface.pressed_key.items) and (selected.len != 0 or j.eq(self.selection.value.path, focus.path))) {
                    self.picked = if (selected.len == 0)
                        .{ .path = focus.path }
                    else
                        try self.selection.value.pick(c.alloc(), focus.path, selected, false);
                }
            }
        }
        if (surface.canvas.active() and target == null) self.active_view = .{ .observer = args.observer, .view_id = args.view_id };
        return .{ .canvas = &surface.canvas, .args = args, .layout = self.layout };
    }
};
