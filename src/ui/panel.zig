//! One Panel belongs to one observer, never to the work. Rebuild from that
//! observer's selection and the current document on each NanoUI frame.
//! Events borrow frame storage: consume or copy them before leaving the view.
//! A preview replaces the previous overlay. Commit/cancel clear the overlay.
//! The host owns validation, merging, undo history and all persistent writes.
const std = @import("std");
const layout = @import("layout.zig");
const targets = @import("targets.zig");
const ui = @import("nanoui").ui;
const automatic_layout = @import("automatic.zig");
const object_list = @import("object_list.zig");
const inputs = @import("inputs.zig");
const menus = @import("menus.zig");
const gestures = @import("gestures.zig");
const Gesture = gestures.Gesture;
const Color = @import("color.zig").Color;
pub const theme = @import("theme.zig");
pub const bindings = @import("bindings.zig");
const Field = bindings.Field;
const Value = bindings.Value;
const Str = bindings.Str;
const Ctx = ui.Context;
const Allocator = std.mem.Allocator;

pub const Selection = struct {
    path: Str = "",
    keys: []const Str = &.{},

    pub fn contains(s: Selection, key: Str) bool {
        for (s.keys) |k| if (eq(k, key)) return true;
        return false;
    }

    pub fn pick(s: Selection, a: Allocator, path: Str, key: Str, extend: bool) !Selection {
        const multi = extend and eq(s.path, path);
        const result = try a.alloc(Str, if (multi) s.keys.len + 1 else 1);
        var n: usize = 0;
        if (multi) for (s.keys) |k| {
            if (!eq(k, key)) {
                result[n] = k;
                n += 1;
            }
        };
        if (!multi or n == s.keys.len) {
            result[n] = key;
            n += 1;
        }
        return .{ .path = path, .keys = result[0..n] };
    }
};

pub const Change = struct { revision: u64, patches: Value };
pub const Action = struct { name: Str, args: Value, revision: u64 };
/// Bring a file from this computer into the environment, then connect it.
/// Without a path the host asks the person to choose one.
pub const Import = struct { field: bindings.Field, revision: u64, path: ?Str = null };
/// Two fields may point at the same composition but place it at different
/// times. Keep the concrete keyed paths, even in a multiple selection.
pub const Source = struct { id: i64, revision: u64, paths: []const Str };
pub const Event = union(enum) {
    none,
    select: Selection,
    import: Import,
    open: Source,
    /// Bring this editor to the large stage.
    stage: Str,
    preview: Change,
    commit: Change,
    action: Action,
    cancel,
    undo,
    redo,
};

/// Optional custom content uses ordinary NanoUI controls in a clipped box.
/// It can share the inspector's selection without taking over its layout.
pub const Slot = struct {
    height: f32,
    ptr: *anyopaque,
    draw: *const fn (*anyopaque, *Ctx, Selection) anyerror!?Selection,
};

/// Host adapter for professional editors. The plugin only sees its own
/// ct_draw/ct_interact request. c.peekId(null) identifies this canvas slot.
pub const Canvas = struct {
    pub const Target = struct {
        id: i64,
        path: Str,
        locate: enum { identity, origin, custom, unknown },

        pub fn needsLocation(self: Target) bool {
            return self.locate == .custom or self.locate == .unknown;
        }
    };
    pub const Provider = struct {
        editor: Str,
        target: ?Target = null,
        standalone: bool = true,
    };
    ptr: *anyopaque,
    /// A pure query against the pinned registry. It never starts a plugin.
    resolve: ?*const fn (*anyopaque, Allocator, editor: Str, slot: Str, target: ?Target) anyerror!?Provider = null,
    draw: *const fn (*anyopaque, *Ctx, editor: Str, width: f32, height: f32, target: ?Target, placement: Str) anyerror!void,
    /// Why the last drawing failed, in words. One broken picture must not
    /// take the controls that could repair it down with it.
    explain: *const fn (*anyopaque, *Ctx, anyerror) Str,
};

/// The host's own controls share the title row with undo and redo.
pub const Tools = struct {
    ptr: *anyopaque,
    draw: *const fn (*anyopaque, *Ctx) anyerror!void,
};

pub const Options = struct {
    id: Str,
    title: Str,
    icon: Str = "slider.horizontal.3",
    schema: Value,
    logic: Value,
    // View controls edit their own fields, while local choices always
    // belong to the composition currently being viewed.
    local_source: ?bindings.Logic = null,
    index: ?bindings.Index = null,
    connections: ?bindings.Connections = null,
    revision: u64,
    selection: Selection = .{},
    can_undo: bool = false,
    can_redo: bool = false,
    slot: ?Slot = null,
    layout: ?Value = null,
    region: ?ui.Size = null,
    bounded: Str = "",
    segments: ?u8 = null,
    actions: ?Value = null,
    canvas: ?Canvas = null,
    tools: ?Tools = null,
    /// Follow a reference to its source. Only a workspace can go there.
    can_open: bool = false,
    /// An editor already shown large. The panel does not draw it twice.
    staged: Str = "",
    /// View settings the author wants at hand, in this order. Null leaves
    /// the choice to the kind of each field.
    tools_first: ?Value = null,
    can_import: bool = false,

    pub fn source(self: *const Options) bindings.Logic {
        return .{ .schema = self.schema, .values = self.logic, .connections = self.connections, .index = self.index };
    }
};

fn eq(a: Str, b: Str) bool {
    return std.mem.eql(u8, a, b);
}

/// The part of a list title before an author's note, for use in a sentence.
pub fn plain(title: Str) Str {
    const end = std.mem.indexOf(u8, title, " · ") orelse std.mem.indexOf(u8, title, "（") orelse title.len;
    return title[0..end];
}

// The menu, two history buttons, and enough room to identify the target.
pub const minWidth = 216;
const heading_height = 46;
const rim_and_groove = 4;
fn insets(w: f32) f32 {
    return if (w < 285) 10 else 16;
}

pub fn minHeight(w: f32) f32 {
    const pad = insets(w);
    const row: f32 = if (w - 2 * pad - 2 < 225) 54 else 32;
    return heading_height + rim_and_groove + 2 * pad + row;
}

pub const listExtra = object_list.listExtra;
pub const listHeight = object_list.listHeight;

pub fn filePath(a: Allocator, url: Str) !?Str {
    if (!std.mem.startsWith(u8, url, "file://")) return null;
    const raw = try a.dupe(u8, url["file://".len..]);
    const path = std.Uri.percentDecodeInPlace(raw);
    return if (std.fs.path.isAbsolute(path)) path else null;
}

pub const Panel = struct {
    arena: std.heap.ArenaAllocator,
    gesture: Gesture = .{},
    just_submitted: ?Gesture = null,
    input: ui.TextBuffer = .{},
    event: Event = .none,
    problem: ?Str = null,
    layout_width: f32 = 0,
    body_scroll: ?u64 = null,
    automatic: bool = false,
    expanded: bool = false,
    initial_selection_handled: bool = false,
    reveal_selection: bool = false,
    collapsed: std.AutoHashMapUnmanaged(u64, bool) = .empty,
    action_id: u64 = 0,
    action_revision: u64 = 0,
    arguments: std.heap.ArenaAllocator,
    draft: ?Action = null,
    importing: bool = false,
    words: [240]u8 = undefined,
    added: ?struct { list: u64, count: usize } = null,
    color: Color = .{},
    submitted_draft: ?Action = null,
    thumbnails: @import("thumbnails.zig").Cache = .{},

    pub fn init(a: Allocator) Panel {
        return .{ .arena = .init(a), .arguments = .init(a) };
    }

    pub fn deinit(self: *Panel) void {
        self.thumbnails.deinit();
        self.input.deinit();
        self.collapsed.deinit(self.arena.child_allocator);
        self.arguments.deinit();
        self.arena.deinit();
    }

    /// An open menu or an armed button has no unpublished edit.
    pub fn hasDraft(self: *const Panel) bool {
        return self.draft != null or self.gesture.mode == .text or self.gesture.mode == .drag;
    }

    pub fn editing(self: *const Panel) bool {
        return self.gesture.mode != .idle or self.draft != null;
    }

    /// The host may reject an otherwise valid typed value. Call in the frame
    /// returning the commit, before show runs again. Preserve the original
    /// revision and targets: retyping may never implicitly rebase a conflict.
    pub fn restoreInput(self: *Panel) bool {
        if (self.submitted_draft) |draft| {
            self.draft = draft;
            self.submitted_draft = null;
        } else {
            self.gesture = self.just_submitted orelse return false;
            self.just_submitted = null;
            self.input.focus();
        }
        self.problem = "提交未通过，输入已保留";
        return true;
    }

    pub fn cancel(self: *Panel) void {
        self.submitted_draft = null;
        self.draft = null;
        gestures.cancelControl(self);
    }

    /// The tools of an editor, in one line above its picture. Every control
    /// is the same one the full form uses, with the same gestures and undo.
    pub fn strip(self: *Panel, c: *Ctx, opts: Options, width: f32) !Event {
        try self.begin(c);
        errdefer self.cancel();
        const colors = theme.palette(c);
        const a = c.alloc();
        ui.key(c, opts.id);
        const all = try bindings.panel(a, opts.source(), "", &.{});
        const Cell = struct {
            field: Field,
            rank: usize,
            w: f32,
            placed: bool = false,

            fn before(_: void, x: @This(), y: @This()) bool {
                return if (x.rank != y.rank) x.rank < y.rank else std.mem.lessThan(u8, x.field.path, y.field.path);
            }

            fn place(item: *@This(), cells: []@This(), ordered: *std.ArrayList(@This())) void {
                if (item.placed) return;
                item.placed = true;
                const f = item.field;
                if (f.prerequisite.len > 0) {
                    // Use sibling paths, never an equally named selector
                    // in a different branch of the editor settings.
                    const prefix = f.path[0 .. f.path.len - f.name.len];
                    for (cells) |*cell| {
                        const other = cell.field;
                        if (eq(other.name, f.prerequisite) and eq(prefix, other.path[0 .. other.path.len - other.name.len])) {
                            cell.place(cells, ordered);
                            break;
                        }
                    }
                }
                ordered.appendAssumeCapacity(item.*);
            }
        };
        var ranked: std.ArrayList(Cell) = .empty;
        const priority = if (opts.tools_first) |first| first.array.items.len else 0;
        for (all) |f| {
            // What the tool is comes first, then how it behaves. Which object
            // is selected is mostly chosen in the picture itself.
            const rank: u8, const w: f32 = switch (f.kind) {
                .option => .{ 0, @min(270, 36 + 58 * @as(f32, @floatFromInt(f.options.len))) },
                .text => if (f.isColor()) .{ 1, 156 } else if (f.isKeyMenu()) .{ 4, 142 } else .{ 5, 142 },
                .number, .integer => .{ 2, 118 },
                .toggle => .{ 3, 104 },
                .list => continue,
            };
            const root = std.mem.sliceTo(f.path[1..], '/');
            const place: usize = if (opts.tools_first) |first| for (first.array.items, 0..) |name, n| {
                if (eq(name.string, root)) break n;
            } else priority + rank else rank;
            try ranked.append(a, .{ .field = f, .rank = place, .w = w });
        }
        std.mem.sort(Cell, ranked.items, {}, Cell.before);
        var cells = try std.ArrayList(Cell).initCapacity(a, ranked.items.len);
        var chosen: usize = 0;
        for (ranked.items) |*cell| {
            cell.place(ranked.items, &cells);
            if (opts.tools_first == null or cell.rank < priority) chosen = cells.items.len;
        }
        var room = width - 24;
        var total: f32 = -12;
        for (cells.items) |cell| total += cell.w + 12;
        const folds = total > room or chosen < cells.items.len;
        // Leave space on the line for the button that shows the rest.
        if (folds) room -= 66;
        const box = ui.div(c).wFull().bg(colors.page).gradient(colors.page.mix(colors.dark, 0.3)).px(12).py(6).gap(6).clip();
        defer box.end();
        var i: usize = 0;
        var more_rows: ?ui.Div = null;
        errdefer if (more_rows) |rows| rows.end();
        var row_index: usize = 0;
        while (row_index == 0 or self.expanded) : (row_index += 1) {
            if (i == cells.items.len) break;
            if (row_index == 1) {
                room = width - 32;
                more_rows = ui.div(c).wFull().maxH(174).gap(6).scrollY();
            }
            const line = ui.div(c).row().wFull().h(54).gap(12);
            defer line.end();
            var x: f32 = 0;
            while (i < cells.items.len and (row_index != 0 or i < chosen) and (x == 0 or x + cells.items[i].w <= room)) : (i += 1) {
                const cell = cells.items[i];
                const slot = ui.div(c).w(@min(cell.w, room)).h(54);
                defer slot.end();
                const style: layout.Control = if (cell.field.kind == .option and cell.field.options.len <= 5) .segments else .auto;
                try self.control(c, cell.field, opts, style, @min(cell.w, 224), true);
                x += cell.w + 12;
            }
            if (folds and row_index == 0) {
                ui.spacer(c);
                const more = ui.div(c).h(54).pt(22);
                defer more.end();
                const d = ui.div(c).h(30).px(8).rounded(6).row().itemsCenter().gap(4).control();
                defer d.end();
                const it = c.interact(d.index, .{ .focusable = true });
                ui.access.describe(c, d.index, .{ .role = .button, .label = if (self.expanded) "收起工具" else "更多工具", .selected = self.expanded, .target = targets.Scope.init(true).toolbar(c, "more") });
                theme.row(d, it, self.expanded);
                ui.text(c, if (self.expanded) "收起" else "更多", theme.tint(colors.detail, colors.sub));
                ui.icon(c, if (self.expanded) "chevron.up" else "chevron.down", .{ .size = 9, .weight = .bold, .color = colors.quiet });
                if (it.clicked) {
                    self.expanded = !self.expanded;
                    c.changed = true;
                }
            }
        }
        if (more_rows) |rows| rows.end();
        self.showProblem(c, targets.Scope.init(true), 0);
        return self.settle(c);
    }

    fn showProblem(self: *Panel, c: *Ctx, scope: targets.Scope, pad: f32) void {
        const message = self.problem orelse return;
        const colors = theme.palette(c);
        const hint = if (self.gesture.mode == .text) self.gesture.field.hint else "";
        const row = ui.div(c).wFull().h(if (hint.len == 0) 28 else 44).px(pad).justifyCenter().gap(3).clip();
        defer row.end();
        _ = row.tooltip(if (hint.len == 0) message else c.print("{s}\n{s}", .{ message, hint }), .{});
        ui.access.describe(c, row.index, .{ .role = .static_text, .label = message, .value = hint, .target = scope.toolbar(c, "problem") });
        ui.text(c, message, theme.tint(colors.detail, colors.error_text));
        if (hint.len != 0) ui.text(c, hint, theme.tint(colors.detail, colors.sub));
    }

    /// Run before any control of this panel is painted.
    fn begin(self: *Panel, c: *Ctx) !void {
        self.event = .none;
        self.just_submitted = null;
        self.submitted_draft = null;
        self.gesture.seen = false;
        if (self.editing() and (!c.window_focused or c.input.key == .escape or c.shortcut(.{ .key = ui.Shortcut.escape }))) {
            if (self.gesture.mode != .idle and c.window_focused) gestures.cancelControl(self) else self.cancel();
            c.changed = true;
        }
        // Handle the press before any control sees it. A control painted above
        // the open entry would otherwise take over the gesture and drop it.
        if (self.gesture.mode == .text and c.input.pressed) {
            if (c.rects.get(self.gesture.id)) |r| if (!r.contains(c.input.mouse)) try inputs.submitText(self, c, false);
        }
    }

    fn settle(self: *Panel, c: *Ctx) Event {
        if (self.gesture.mode != .idle and !self.gesture.seen) self.cancel();
        if (self.event != .none) c.changed = true;
        return self.event;
    }

    pub fn show(self: *Panel, c: *Ctx, opts: Options) !Event {
        const colors = theme.palette(c);
        try self.begin(c);
        errdefer self.cancel();
        ui.key(c, opts.id);
        const pane = theme.surface(ui.div(c).sizeFull().clip(), .panel, 9, null);
        defer pane.end();
        const rect = c.rects.get(c.node(pane.rim.index).id);
        const w = if (opts.region) |region| region.w else if (rect) |r| r.w else c.size.w;
        const h = if (opts.region) |region| region.h else if (rect) |r| r.h else c.size.h;
        self.body_scroll = null;
        // The label column adapts to this panel's width. Re-read the final
        // field widths after a resize so range tracks use the new insets.
        if (rect == null or w != self.layout_width) {
            self.layout_width = w;
            c.frameIn(0);
        }
        const pad = insets(w);
        const scope = targets.Scope.init(opts.local_source != null);
        const head = theme.chrome(ui.div(c).row().wFull().h(heading_height).pl(pad).pr(10).itemsCenter().gap(6).clip());
        if (w >= 285) ui.icon(c, opts.icon, .{ .size = 15, .frame = 20, .weight = .medium, .color = colors.accent });
        const heading = ui.div(c).wFull().clip().tooltip(opts.title, .{});
        ui.text(c, opts.title, colors.title);
        heading.end();
        if (opts.tools) |tools| try tools.draw(tools.ptr, c);
        if (theme.iconTarget(c, "arrow.uturn.backward", "撤销", opts.can_undo and self.draft == null, scope.toolbar(c, "undo"))) self.event = .undo;
        if (theme.iconTarget(c, "arrow.uturn.forward", "重做", opts.can_redo and self.draft == null, scope.toolbar(c, "redo"))) self.event = .redo;
        head.end();
        theme.groove(c);

        if (self.draft) |draft| {
            try self.actionForm(c, opts, draft, w, h, pad);
        } else if (opts.layout != null and opts.layout.? != .null and !self.automatic) {
            try layout.draw(self, c, opts, w, @max(0, h - heading_height - rim_and_groove), pad);
        } else {
            try automatic_layout.draw(self, c, opts, w, h, pad, heading_height + rim_and_groove);
        }
        if (self.gesture.mode != .idle and !self.gesture.seen) self.cancel();
        self.showProblem(c, scope, pad);
        return self.settle(c);
    }

    // Reuse the runtime's allowed values without querying every resource or
    // composition on every frame. Dynamic choices stay in the scoped menu.
    fn fieldHint(c: *Ctx, f: Field, path: Str, source: bindings.Logic) !Str {
        if (f.prerequisite.len > 0) {
            const prefix = f.path[0 .. f.path.len - f.name.len];
            return c.print("{s} · 先选 {s}{s}", .{ path, prefix, f.prerequisite });
        }
        if (eq(f.type_name, "member")) return c.print("{s} · 来源 {s} · 集合 {s}", .{ path, f.source, f.collection });
        if (eq(f.type_name, "local")) return c.print("{s} · 从 {s} 选择", .{ path, f.target });
        if (source.connections) |connections| if (connections.constraint) |describe| {
            const allowed = try describe(c.alloc(), f.schema);
            if (allowed.len != 0) return c.print("{s} · {s}", .{ path, allowed });
        };
        return path;
    }

    pub fn control(self: *Panel, c: *Ctx, field: Field, opts: Options, style: layout.Control, width: f32, authored: bool) !void {
        var f = field;
        const colors = theme.palette(c);
        const scope = targets.Scope.init(opts.local_source != null);
        const identity = try targets.Field.init(c, if (self.draft) |draft| scope.argument(c, draft.name) else scope, f);
        const logic = opts.local_source orelse opts.source();
        f.hint = try fieldHint(c, f, identity.path, logic);
        ui.key(c, identity.path);
        const compact = width < 250;
        const stacked = width < 190 or (authored and width < 225);
        const box = ui.div(c).wFull().clip();
        defer box.end();
        const tip = c.print("{s}\n{s}", .{ if (f.description.len > 0) f.description else f.title, f.hint });
        if (stacked) {
            const name = ui.div(c).row().wFull().h(22).gap(4).itemsCenter().tooltip(tip, .{});
            ui.text(c, f.title, colors.body);
            if (width < 152 and f.unit.len != 0) ui.text(c, f.unit, colors.detail);
            name.end();
        }
        const lines: f32 = @floatFromInt(if (authored) f.display.lines else 1);
        const row = ui.div(c).row().h(if (lines > 1) 14 + 18 * lines else 32).wFull().gap(if (compact) 4 else 8).itemsCenter();
        defer row.end();
        if (!stacked) {
            // Measure only mounted labels. Long names may borrow spare width
            // while leaving space for the value, its unit and the reset button.
            const base = @max(48, width * 0.25);
            const room = @min(100, width - 132);
            const wanted = @ceil(c.text.width(f.title, colors.body)) + 2;
            const label = ui.div(c).w(@min(room, @max(base, wanted))).clip().tooltip(tip, .{});
            ui.text(c, f.title, colors.body);
            label.end();
        }
        const rev = opts.revision;
        const first_item = c.a11y_items.items.len;
        switch (f.kind) {
            .number, .integer => if (eq(f.type_name, "ref") or eq(f.type_name, "asset"))
                try menus.connection(self, c, f, opts, logic, identity)
            else
                try inputs.number(self, c, f, rev, compact, style, stacked and width < 152),
            .text => if (f.isKeyMenu())
                try menus.menu(self, c, f, rev, logic, identity)
            else
                try inputs.textBox(self, c, f, rev, lines),
            .toggle => try inputs.toggle(self, c, f, rev),
            .option => try menus.options(self, c, f, rev, compact, style, identity),
            .list => unreachable,
        }
        try identity.bind(c, first_item);
        for (c.a11y_items.items[first_item..]) |*item| {
            if (item.hint.len == 0 and item.role != .option) item.hint = f.hint;
        }
        ui.key(c, "reset");
        // An unchanged value has nothing to go back to. Keep the column so
        // the field never changes width under a drag.
        if (!f.resettable()) {
            ui.div(c).size(22, 26).end();
        } else if (theme.resetInteraction(c, c.print("复位{s}", .{f.title}), identity.reset(c))) |it| {
            const reset = if (self.draft == null and (it.pressed or it.clicked)) try logic.prepareRef(c.alloc(), f) else f;
            if (try gestures.press(self, c, reset, rev, it)) try gestures.finish(self, c, .reset);
        }
    }

    pub fn objects(self: *Panel, c: *Ctx, f: Field, opts: Options, height: f32, width: f32) !void {
        return object_list.draw(self, c, f, opts, height, width);
    }

    fn command(c: *Ctx, title: Str, symbol: Str, target: ui.access.Target) ui.Interaction {
        const colors = theme.palette(c);
        const d = ui.div(c).wFull().h(30).control();
        const it = c.interact(d.index, .{ .focusable = true });
        const face = theme.surface(d, if (it.pressed) .pressed else .button, 6, it);
        defer face.end();
        ui.access.describe(c, d.index, .{ .role = .button, .label = title, .target = target });
        _ = face.content.row().center().gap(6).px(6).clip().pt(if (it.pressed) 1 else 0);
        ui.icon(c, symbol, .{ .size = 12, .color = colors.sub });
        ui.text(c, title, theme.tint(colors.body, colors.text));
        return it;
    }

    /// Explicit actions bind the supplied arguments. Unbound actions with
    /// parameters first open a local draft, then submit a single host event.
    pub fn action(self: *Panel, c: *Ctx, opts: Options, name: Str, decl: Value, args: ?Value) !void {
        const schema = layout.get(decl, "args") orelse .null;
        const fields = layout.get(schema, "fields") orelse .null;
        const prompt = args == null and fields == .object and fields.object.count() != 0;
        const scope = targets.Scope.init(opts.local_source != null);
        const it = command(c, layout.word(decl, "title", name), if (prompt) "slider.horizontal.3" else "play.fill", scope.command(c, "action", name));
        if (it.pressed and c.input.pressed or it.clicked and !c.input.released) {
            self.action_id = it.id;
            self.action_revision = opts.revision;
        }
        if (it.clicked and self.action_id == it.id) {
            self.action_id = 0;
            if (prompt) {
                _ = self.arguments.reset(.retain_capacity);
                const a = self.arguments.allocator();
                self.draft = .{ .name = try a.dupe(u8, name), .args = try bindings.defaults(a, schema), .revision = self.action_revision };
                c.changed = true;
            } else self.event = .{ .action = .{ .name = name, .args = args orelse .{ .object = .empty }, .revision = self.action_revision } };
        }
    }

    fn actionForm(self: *Panel, c: *Ctx, opts: Options, draft: Action, width: f32, height: f32, pad: f32) !void {
        const colors = theme.palette(c);
        const decl = layout.get(opts.actions orelse .null, draft.name) orelse return self.cancel();
        const schema = layout.get(decl, "args") orelse return self.cancel();
        const fields = try bindings.panel(c.alloc(), .{ .schema = schema, .values = draft.args }, "", &.{});
        ui.key(c, "arguments");
        const form = ui.div(c).sizeFull().p(pad).gap(9);
        defer form.end();
        const short = height < 224;
        if (short) _ = form.scrollY();
        ui.text(c, layout.word(decl, "title", draft.name), colors.title);
        {
            const fields_box = ui.div(c).wFull().gap(9);
            if (!short) _ = fields_box.hFull().scrollY();
            self.body_scroll = c.node(if (short) form.index else fields_box.index).id;
            defer fields_box.end();
            for (fields) |argument| {
                var f = argument;
                // An array argument is a value, not an observer selection.
                if (f.kind == .list) f.kind = .text;
                try self.control(c, f, opts, .auto, width - 2 * pad, true);
            }
        }
        // Only scalar controls write into this short-lived form. No operation
        // in the form modifies logic, adds a revision or starts a preview.
        if (self.event == .commit) {
            const a = self.arguments.allocator();
            // One parent edit can also clear several selected descendants.
            for (self.event.commit.patches.array.items) |patch| {
                const path = layout.word(patch, "path", "");
                var parts = std.mem.tokenizeScalar(u8, path, '/');
                var target = &self.draft.?.args;
                while (parts.next()) |key| target = target.object.getPtr(key) orelse return error.InvalidArgument;
                const value = layout.get(patch, "value") orelse return error.InvalidArgument;
                target.* = try bindings.clone(a, value);
            }
        }
        self.event = .none;
        const buttons = ui.div(c).row().wFull().gap(8);
        defer buttons.end();
        const scope = targets.Scope.init(opts.local_source != null);
        if (command(c, "取消", "xmark", scope.command(c, "cancel", draft.name)).clicked) self.cancel();
        if (command(c, "执行", "play.fill", scope.command(c, "submit", draft.name)).clicked and self.draft != null and self.gesture.mode == .idle) {
            self.event = .{ .action = self.draft.? };
            self.submitted_draft = self.draft;
            self.draft = null;
            self.problem = null;
        }
    }
};
