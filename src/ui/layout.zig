//! Manifest layout. References point into the same controls as the complete
//! inspector. No composition or editor name is interpreted by the renderer.
const std = @import("std");
const ui = @import("nanoui").ui;
const theme = @import("theme.zig");
const b = @import("bindings.zig");
const V = b.Value;
const S = b.Str;
const Ctx = ui.Context;
const inspector = @import("panel.zig");
const Panel = inspector.Panel;
const Options = inspector.Options;

pub const Control = enum { auto, number, slider, knob, toggle, segments, menu, text };
const Kind = enum { column, row, group, field, list, action, canvas };

pub fn get(v: V, key: S) ?V {
    return if (v == .object) v.object.get(key) else null;
}

pub fn word(v: V, key: S, fallback: S) S {
    const x = get(v, key) orelse return fallback;
    return if (x == .string) x.string else fallback;
}

/// The schema node a layout path refers to, without reading any values.
fn declared(schema: V, path: S) ?V {
    var node = schema;
    var parts = std.mem.tokenizeScalar(u8, path, '/');
    while (parts.next()) |part| {
        node = if (get(node, "items")) |items| items else get(get(node, "fields") orelse return null, part) orelse return null;
    }
    return node;
}

/// With several objects selected, a control stays while any of them uses it.
fn relevant(c: *Ctx, opts: Options, rule: V) bool {
    const wanted = get(rule, "is") orelse return true;
    const path = word(rule, "path", "");
    const f = (b.fieldAt(c.alloc(), opts.source(), path, opts.selection.path, opts.selection.keys) catch return false) orelse return false;
    for (f.targets) |target| for (wanted.array.items) |value| {
        if (value == .string and target.value == .string and std.mem.eql(u8, value.string, target.value.string)) return true;
        if (value == .bool and target.value == .bool and value.bool == target.value.bool) return true;
    };
    return false;
}

/// Name the list that still needs a choice. Start from the outermost one,
/// since an inner list cannot appear before its parent is chosen.
fn missing(c: *Ctx, opts: Options, path: S) S {
    var from: usize = 0;
    while (std.mem.indexOfPos(u8, path, from, "/@")) |at| : (from = at + 2) {
        const list = path[0..at];
        const count = (b.rowCount(c.alloc(), opts.source(), list, opts.selection.path, opts.selection.keys) catch null) orelse continue;
        const picked = opts.selection;
        const chosen = (std.mem.eql(u8, list, picked.path) and picked.keys.len != 0) or b.ancestorKey(picked.path, list) != null;
        if (chosen) continue;
        const title = inspector.plain(word(declared(opts.schema, list) orelse .null, "title", list));
        if (count == 0) return c.print("添加{s}后可在这里调整", .{title});
        return c.print("在「{s}」里选一项", .{title});
    }
    return "请先选择对象";
}

/// Measurement visits only declarations. Binding a field, shaping text,
/// registering a hit area or asking a plugin for pixels waits for visibility.
const Node = struct {
    declaration: V,
    id: u64,
    placement: S,
    kind: Kind,
    w: f32,
    h: f32 = 32,
    children: []const Node = &.{},
    folded: bool = false,
    pending: bool = false,
    provider: ?inspector.Canvas.Provider = null,

    fn providerFor(c: *Ctx, opts: Options, definition: V) !?inspector.Canvas.Provider {
        const editor = word(definition, "editor", "");
        const slot = word(definition, "slot", "");
        var target: ?inspector.Canvas.Target = null;
        if (get(definition, "path")) |path| {
            const s = opts.selection;
            const f = b.fieldAt(c.alloc(), opts.source(), path.string, s.path, s.keys) catch |err| switch (err) {
                error.MissingTarget => return null,
                else => return err,
            };
            const field = f orelse return null;
            if (field.targets.len != 1) return null;
            const ref = field.targets[0];
            if (ref.value != .integer or ref.value.integer <= 0) return null;
            const mode = word(declared(opts.schema, path.string) orelse .null, "locate", "");
            target = .{
                .id = ref.value.integer,
                .path = ref.path,
                .locate = if (std.mem.eql(u8, mode, "identity")) .identity else if (std.mem.eql(u8, mode, "origin")) .origin else if (std.mem.eql(u8, mode, "custom")) .custom else .unknown,
            };
        }
        if (opts.canvas) |custom| if (custom.resolve) |resolve| {
            return resolve(custom.ptr, c.alloc(), editor, slot, target);
        };
        if (editor.len == 0) return null;
        return .{ .editor = editor };
    }

    fn firstList(self: Node) ?S {
        if (self.kind == .list) return word(self.declaration, "path", "");
        for (self.children) |child| if (child.firstList()) |path| return path;
        return null;
    }

    // This only tests the shape of the selection. Resolve row keys and
    // build controls when their rows are actually in the viewport.
    fn waiting(path: S, selected: inspector.Selection) bool {
        const end = std.mem.findLast(u8, path, "/@/") orelse return false;
        if (selected.keys.len == 0) return true;
        var expected = std.mem.tokenizeScalar(u8, path[0..end], '/');
        var actual = std.mem.tokenizeScalar(u8, selected.path, '/');
        while (expected.next()) |want| {
            const have = actual.next() orelse return true;
            if (std.mem.eql(u8, want, "@") and have[0] == '@') continue;
            if (!std.mem.eql(u8, want, have)) return true;
        }
        return if (actual.next()) |extra| extra[0] != '@' else false;
    }

    fn gap(n: Node) f32 {
        return if (n.kind == .group) 8 else 10;
    }

    fn fieldHeight(schema: V, path: S, width: f32) f32 {
        const spec = declared(schema, path) orelse return 32;
        const lines = get(get(spec, "display") orelse .null, "lines") orelse V{ .integer = 1 };
        const box: f32 = if (lines == .integer and lines.integer > 1) 14 + 18 * @as(f32, @floatFromInt(@min(lines.integer, 12))) else 32;
        return if (width < 225) box + 22 else box;
    }

    fn measure(panel: *Panel, c: *Ctx, opts: Options, definition: V, id: u64, width: f32, placement: S) !Node {
        const selected = opts.selection;
        const kind = std.meta.stringToEnum(Kind, word(definition, "kind", "")) orelse return error.InvalidLayoutKind;
        var n = Node{ .declaration = definition, .kind = kind, .id = id, .w = width, .placement = placement };
        switch (kind) {
            .field, .list => {
                const path = word(definition, "path", "");
                n.pending = waiting(path, selected);
                if (!n.pending) n.h = if (kind == .list) blk: {
                    // Only the count is needed here. Labels wait until the
                    // list is in the viewport.
                    const rows = b.rowCount(c.alloc(), opts.source(), path, selected.path, selected.keys) catch null;
                    break :blk inspector.listHeight(rows orelse 1, 5) + inspector.listExtra(width);
                } else fieldHeight(opts.schema, path, width);
            },
            .action => {},
            .canvas => {
                const size = get(definition, "height") orelse return error.MissingCanvasHeight;
                const height = b.number(size) catch return error.InvalidCanvasHeight;
                if (@trunc(height) != height or height < 48 or height > 1024) return error.InvalidCanvasHeight;
                n.h = 0;
                const provider = try providerFor(c, opts, definition) orelse return n;
                if (provider.target == null and std.mem.eql(u8, provider.editor, opts.staged)) return n;
                n.provider = provider;
                n.h = if (provider.target != null and provider.target.?.needsLocation()) 64 else @floatCast(height);
            },
            .column, .row, .group => {
                const children = get(definition, "children") orelse return error.InvalidLayoutChildren;
                if (children != .array or children.array.items.len == 0) return error.InvalidLayoutChildren;
                if (kind == .group) {
                    const initial = get(definition, "collapsed") orelse V{ .bool = false };
                    n.folded = panel.collapsed.get(id) orelse (initial == .bool and initial.bool);
                    n.h = 25;
                    if (n.folded) return n;
                } else n.h = 0;
                const count: f32 = @floatFromInt(children.array.items.len);
                const per_cell = (width - n.gap() * (count - 1)) / count;
                // No widget gets less space than a compact field with its
                // reset button. Stacking preserves the declaration path.
                if (kind == .row and per_cell < 80) n.kind = .column;
                const row = n.kind == .row;
                const span = if (row) @max(1, per_cell) else width;
                const measured = try c.alloc().alloc(Node, children.array.items.len);
                var used: usize = 0;
                for (children.array.items, 0..) |child, i| {
                    if (get(child, "when")) |rule| if (!relevant(c, opts, rule)) continue;
                    const key = std.hash.Wyhash.hash(id, std.mem.asBytes(&i));
                    // Declaration position survives hidden siblings, scrolling and reflow.
                    const place = if (get(child, "children") != null or std.mem.eql(u8, word(child, "kind", ""), "canvas"))
                        c.print("{s}.{d}", .{ placement, i })
                    else
                        "";
                    const out = try measure(panel, c, opts, child, key, span, place);
                    if (out.kind == .canvas and out.provider == null) continue;
                    // One hint for a run of controls awaiting the same selection.
                    if (out.pending and used > 0 and measured[used - 1].pending) continue;
                    if (row) n.h = @max(n.h, out.h) else n.h += out.h + if (used == 0 and kind != .group) 0 else n.gap();
                    measured[used] = out;
                    used += 1;
                }
                n.children = measured[0..used];
                n.pending = kind != .group and used == 1 and measured[0].pending;
            },
        }
        return n;
    }
};

const Viewport = struct { top: f32, bottom: f32 };

pub fn draw(panel: *Panel, c: *Ctx, opts: Options, width: f32, height: f32, pad: f32) !void {
    ui.key(c, "manifest");
    const body = ui.div(c).sizeFull().p(pad).scrollY();
    defer body.end();
    const id = c.node(body.index).id;
    panel.body_scroll = id;
    const root = try Node.measure(panel, c, opts, opts.layout.?, id, @max(1, width - 2 - pad * 2), "root");
    if (!panel.initial_selection_handled) {
        panel.initial_selection_handled = true;
        if (opts.selection.path.len == 0 and opts.selection.keys.len == 0 and panel.event == .none) {
            if (root.firstList()) |path| {
                const list = b.fieldAt(c.alloc(), opts.source(), path, "", &.{}) catch |err| switch (err) {
                    error.MissingTarget => null,
                    else => return err,
                };
                // Start on the first object. Its parameters are what most
                // people came for, and choosing a row never edits the work.
                if (list) |f| if (f.count() != 0) {
                    panel.event = .{ .select = try opts.selection.pick(c.alloc(), f.path, f.rowAt(0).key, false) };
                };
            }
        }
    }
    const offset = @min(ui.scrollOffset(c, id, .y), @max(0, root.h + pad * 2 - height));
    const view = Viewport{ .top = offset - pad, .bottom = offset + height - pad };
    try render(panel, c, opts, root, 0, view);
}

fn render(panel: *Panel, c: *Ctx, opts: Options, n: Node, top: f32, visible: Viewport) anyerror!void {
    const colors = theme.palette(c);
    const node = n.declaration;
    switch (n.kind) {
        .column, .row, .group => {
            const line = n.kind == .row;
            const container = ui.div(c).wFull().h(n.h).gap(n.gap());
            defer container.end();
            if (line) _ = container.row().itemsCenter();
            var y = top;
            if (n.kind == .group) {
                const title = word(node, "title", "");
                const header = ui.div(c).row().wFull().h(25).itemsCenter().gap(7).px(4).rounded(5).clip().control().tooltip(title, .{});
                defer header.end();
                const it = c.interact(header.index, .{ .focusable = true });
                if (it.clicked) {
                    try panel.collapsed.put(panel.arena.child_allocator, n.id, !n.folded);
                    c.changed = true;
                }
                c.addA11y(header.index, .button, title, if (n.folded) "折叠" else "展开", !n.folded, true);
                theme.row(header, it, false);
                const color = if (it.hovered or it.focus_visible) colors.active_text else colors.text;
                ui.icon(c, if (n.folded) "chevron.right" else "chevron.down", .{ .size = 11, .weight = .semibold, .color = if (n.folded) colors.quiet else colors.accent });
                ui.text(c, title, theme.tint(colors.section, color));
                ui.div(c).wFull().h(1).bg(colors.line).end();
                y += 25 + n.gap();
            }
            // Keep a single spacer for each run of unmounted controls.
            var skipped: f32 = 0;
            for (n.children) |child| {
                const offset = if (line) top + (n.h - child.h) * 0.5 else y;
                if (!line) y += child.h + n.gap();
                const margin: f32 = if (child.kind == .canvas) 0 else 40;
                if (!line and (offset > visible.bottom + margin or offset + child.h < visible.top - margin)) {
                    skipped += child.h + n.gap();
                    continue;
                }
                if (skipped > 0) {
                    ui.div(c).h(skipped - n.gap()).end();
                    skipped = 0;
                }
                ui.keyInt(c, child.id);
                const cell = ui.div(c).wFull().h(child.h).clip();
                defer cell.end();
                try render(panel, c, opts, child, offset, visible);
            }
            if (skipped > 0) ui.div(c).h(skipped - n.gap()).end();
        },
        .list, .field => {
            const path = word(node, "path", "");
            const s = opts.selection;
            const bound = b.fieldAt(c.alloc(), opts.source(), path, s.path, s.keys) catch |err| switch (err) {
                // The declaration may reference a specific row or index that
                // no longer exists. Leave other controls, including Add, live.
                error.MissingTarget => if (std.mem.find(u8, path, "/@/") != null) return err else null,
                else => return err,
            };
            const f = bound orelse {
                const empty = ui.div(c).wFull().h(n.h).justifyCenter().clip().tooltip(path, .{});
                defer empty.end();
                ui.text(c, if (std.mem.find(u8, path, "/@/") != null) missing(c, opts, path) else "当前对象不存在", colors.detail);
                return;
            };
            if (n.kind == .list) {
                try panel.objects(c, f, opts, n.h, n.w);
            } else {
                const ctl = std.meta.stringToEnum(Control, word(node, "control", "auto")) orelse return error.InvalidControl;
                try panel.control(c, f, opts, ctl, n.w, true);
            }
        },
        .action => {
            const action = word(node, "name", "");
            const declaration = get(opts.actions orelse return error.MissingAction, action) orelse return error.MissingAction;
            try panel.action(c, opts, action, declaration, get(node, "args"));
        },
        .canvas => {
            const provider = n.provider orelse return;
            // A custom ref may have zero or several answers. Do not invoke
            // a locator while laying out controls or guess a position to edit.
            if (provider.target) |target| if (target.needsLocation()) {
                const note = ui.div(c).row().wFull().h(n.h).itemsCenter().gap(8).px(8).clip();
                defer note.end();
                if (opts.can_open) {
                    if (theme.iconTarget(c, "arrow.up.right", c.print("进入来源 #{d}", .{target.id}), true, .{ .id = c.print("locate/{s}{s}", .{ provider.editor, target.path }), .scope = "inspector", .action = "openSource" })) {
                        const paths = try c.alloc().alloc(S, 1);
                        paths[0] = target.path;
                        panel.event = .{ .open = .{ .id = target.id, .revision = opts.revision, .paths = paths } };
                    }
                }
                var text = theme.tint(colors.detail, colors.sub);
                text.wrap = true;
                text.truncate = .none;
                const hint = if (target.locate == .custom) "进入来源后确认位置和分支" else "引用未声明位置映射，请打开来源编辑";
                ui.text(c, c.print("#{d} · {s}", .{ target.id, hint }), text);
                return;
            };
            const frame = ui.div(c).row().wFull().h(n.h).bg(colors.dark).clip();
            defer frame.end();
            if (top >= visible.bottom or top + n.h <= visible.top) return;
            if (opts.canvas) |custom| {
                const editor = provider.editor;
                const enlarge = opts.can_open and provider.standalone and provider.target == null;
                const width = @max(0, n.w - @as(f32, if (enlarge) 36 else 0));
                custom.draw(custom.ptr, c, editor, width, n.h, provider.target, n.placement) catch |err| {
                    const note = ui.div(c).absolute().offset(0, 0).size(width, n.h).center().gap(8).px(16).clip();
                    defer note.end();
                    ui.icon(c, "exclamationmark.triangle", .{ .size = 16, .color = colors.quiet });
                    var style = theme.tint(colors.detail, colors.sub);
                    style.wrap = true;
                    style.truncate = .none;
                    ui.text(c, custom.explain(custom.ptr, c, err), style);
                    return;
                };
                if (enlarge) {
                    const corner = ui.div(c).w(36).hFull().p(5).bg(colors.bar);
                    defer corner.end();
                    ui.key(c, "enlarge");
                    if (theme.iconTarget(c, "arrow.up.left.and.arrow.down.right", "在舞台上编辑", true, .{ .id = c.print("canvas/{s}", .{editor}), .scope = "inspector", .action = "editOnStage" }))
                        panel.event = .{ .stage = editor };
                }
            } else {
                _ = frame.center();
                ui.text(c, "编辑器未连接", colors.detail);
            }
        },
    }
}
