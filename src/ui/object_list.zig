//! Virtualized lists share the same selection, row commands and keyboard behavior in both layouts.
const std = @import("std");
const ui = @import("nanoui").ui;
const inspector = @import("panel.zig");
const Panel = inspector.Panel;
const bindings = @import("bindings.zig");
const Field = bindings.Field;
const Ctx = ui.Context;
const Str = bindings.Str;
const Options = inspector.Options;
const theme = @import("theme.zig");
const targets = @import("targets.zig");
const layout = @import("layout.zig");
const gestures = @import("gestures.zig");

pub fn listExtra(width: f32) f32 {
    return if (width < 124) 48 else if (width < 196) 20 else 0;
}

pub fn listHeight(count: usize, limit: f32) f32 {
    // Show part of the next row when there is more to scroll to.
    const n: f32 = @floatFromInt(@max(1, count));
    return 34 + 8 + 26 * if (n <= limit) n else limit + 0.4;
}

pub fn draw(self: *Panel, c: *Ctx, f: Field, opts: Options, height: f32, width: f32) !void {
    const colors = theme.palette(c);
    const selected = opts.selection;
    const scope = targets.Scope.init(opts.local_source != null);
    ui.key(c, f.path);
    const group = ui.div(c).wFull().h(height);
    defer group.end();
    // Four 26-point buttons need 122 points with gaps. Give the
    // caption its own line first, then wrap the buttons in pairs.
    const stacked = width < 196;
    const grid = width < 124;
    const header_h: f32 = if (grid) 82 else if (stacked) 54 else 34;
    var line = ui.div(c).row().wFull().h(if (stacked) 26 else 34).itemsCenter().gap(6);
    const caption = ui.div(c).wFull().row().gap(6).clip().tooltip(f.title, .{});
    ui.text(c, f.title, colors.body);
    ui.textf(c, colors.detail, "{d}", .{f.count()});
    caption.end();
    const keys: []const Str = if (std.mem.eql(u8, f.path, selected.path)) selected.keys else &.{};
    const has_keys = keys.len > 0;
    const can_move = has_keys and f.count() > keys.len;
    const controls = [_]struct { bindings.ListEdit, Str, Str, bool }{
        .{ .up, "chevron.up", "上移", can_move },
        .{ .down, "chevron.down", "下移", can_move },
        .{ .add, "plus", "添加", f.count() < f.max_items },
        .{ .remove, "minus", "移除", has_keys and f.count() -| keys.len >= f.min_items },
    };
    for (controls, 0..) |button, index| {
        if ((stacked and index == 0) or (grid and index == 2)) {
            line.end();
            line = ui.div(c).row().wFull().h(28).center().gap(6);
        }
        const edit, const icon, const label, const enabled = button;
        ui.key(c, @tagName(edit));
        if (theme.iconInteraction(c, icon, label, enabled, scope.list(c, f.path, @tagName(edit)))) |it| {
            const clicked = try gestures.press(self, c, f, opts.revision, it);
            if ((it.pressed and c.input.pressed) or (it.clicked and !c.input.released)) {
                const a = self.arena.allocator();
                const captured = try a.alloc(Str, keys.len);
                for (keys, captured) |key, *out| out.* = try a.dupe(u8, key);
                self.gesture.keys = captured;
            }
            if (clicked) {
                const g = self.gesture;
                var target = g.field;
                if (edit == .add and self.draft == null) {
                    const logic = opts.local_source orelse opts.source();
                    const made = try bindings.newRow(c.alloc(), logic, layout.get(f.schema, "items") orelse .null, f.item_default, f.value.array.items);
                    if (made.missing) |title| {
                        self.gesture = .{};
                        self.problem = std.fmt.bufPrint(&self.words, "{s} · 要先有能接到「{s}」的内容，才能添加", .{ f.path, title }) catch "要先有可用的来源，才能添加";
                        continue;
                    }
                    target.item_default = made.value;
                    self.added = .{ .list = std.hash.Wyhash.hash(0, f.path), .count = f.count() };
                }
                const patches = try target.listPatches(c.alloc(), g.keys, edit);
                if (patches.array.items.len > 0) self.event = .{ .commit = .{ .revision = g.revision, .patches = patches } };
                self.gesture = .{};
            }
        }
    }
    line.end();
    // Continue on the row that was just added, not on the previous one.
    if (self.added) |added| if (added.list == std.hash.Wyhash.hash(0, f.path)) {
        if (f.count() == added.count + 1 and self.event == .none)
            self.event = .{ .select = try selected.pick(c.alloc(), f.path, f.rowAt(added.count).key, false) };
        if (f.count() != added.count) self.added = null;
    };
    const well = theme.surface(ui.div(c).wFull().grow(), .well, 7, null);
    defer well.end();
    const path = f.path;
    const ancestor = if (selected.keys.len == 0) null else bindings.ancestorKey(selected.path, path);
    if (f.count() == 0) {
        _ = well.content.center();
        ui.text(c, if (f.max_items > 0) c.print("还没有{s}，点 ＋ 添加", .{inspector.plain(f.title)}) else "没有内容", colors.detail);
        return;
    }
    const list_id = c.peekId(null);
    // An explicit entry selection may be far below the visible rows.
    // Reveal it once, leaving subsequent scrolling up to the observer.
    if (self.reveal_selection and std.mem.eql(u8, path, selected.path)) {
        if (c.rects.get(list_id)) |r| {
            self.reveal_selection = false;
            var first = f.count();
            for (selected.keys) |key| {
                if (f.position(key)) |i| first = @min(first, i);
            }
            if (first < f.count()) {
                const top = @as(f32, @floatFromInt(first)) * 26;
                ui.setScrollOffset(c, list_id, .y, @max(0, top - (r.h - 32) / 2));
            }
        } else c.changed = true;
    }
    var desired_focus: ?u64 = null;
    defer if (desired_focus) |next| {
        c.focus = next;
        c.focus_indicated = true;
    };
    var rows = ui.list(c, .{ .count = f.count(), .row_height = 26, .overscan = 1, .padding = .all(3) });
    defer rows.end();
    // Tabular digits make the last row a stable width sample across scroll positions.
    const number_format = "{d:0>2}";
    const number_width = @max(18, @ceil(c.text.width(c.print(number_format, .{f.count()}), colors.detail)));
    while (rows.next()) |i| {
        const item = f.rowAt(i);
        const on = if (ancestor) |key| std.mem.eql(u8, item.key, key) else std.mem.eql(u8, path, selected.path) and selected.contains(item.key);
        ui.key(c, item.key);
        const row = ui.div(c).wFull().h(26).px(if (grid) 4 else 9).row().itemsCenter().gap(if (grid) 4 else 8).rounded(4);
        defer row.end();
        const it = c.interact(row.index, .{ .focusable = true });
        const title = if (item.label.len != 0) item.label else inspector.plain(f.title);
        const name_for_access = if (item.label.len != 0) title else c.print("{s} {d}", .{ title, i + 1 });
        ui.access.describe(c, row.index, .{ .role = .row, .label = name_for_access, .selected = on, .target = scope.row(c, path, item.key) });
        theme.rowTint(row, it, on, colors.selected);
        const number_cell = ui.div(c).w(number_width);
        ui.textf(c, theme.tint(colors.detail, if (on) colors.selected else colors.quiet), number_format, .{i + 1});
        number_cell.end();
        const name = ui.div(c).grow().clip();
        const brief = if (item.label.len != 0) "" else blk: {
            if (opts.connections) |links| {
                const from = try bindings.sourceTitle(c.alloc(), links, f, i);
                if (from.len != 0) break :blk from;
            }
            // The list has names and this one is just not filled in yet.
            if (layout.get(f.schema, "label") != null) break :blk c.print("未命名{s}", .{inspector.plain(f.title)});
            break :blk try bindings.summary(c.alloc(), f, i);
        };
        ui.text(c, if (brief.len != 0) brief else title, theme.tint(if (brief.len != 0) colors.detail else colors.body, if (on) colors.text else colors.sub));
        name.end();
        if (on) ui.icon(c, "checkmark", .{ .size = 11, .color = colors.selected, .weight = .bold });
        if (it.focused and (c.input.key == .down or c.input.key == .up)) {
            const index = if (c.input.key == .down) @min(i + 1, f.count() - 1) else i -| 1;
            if (index == i) continue;
            const next = f.rowAt(index).key;
            desired_focus = std.hash.Wyhash.hash(list_id, next);
            const top: f32 = @as(f32, @floatFromInt(index)) * 26;
            const offset = ui.scrollOffset(c, list_id, .y);
            ui.setScrollOffset(c, list_id, .y, std.math.clamp(offset, @max(0, top + header_h + 34 - height), top));
            self.event = .{ .select = try selected.pick(c.alloc(), path, next, c.input.shift) };
        } else if (it.clicked) {
            const extend = c.input.shift or c.input.cmd or c.input.ctrl;
            self.event = .{ .select = try selected.pick(c.alloc(), path, item.key, extend) };
        }
    }
}
