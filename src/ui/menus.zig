//! Enum choices, object and resource selectors, and links to source compositions.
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

pub fn options(self: *Panel, c: *Ctx, f: Field, rev: u64, compact: bool, style: layout.Control, identity: targets.Field) !void {
    const colors = theme.palette(c);
    if (style == .menu or (style != .segments and (f.options.len > 3 or (compact and f.options.len > 2))))
        return menu(self, c, f, rev, null, identity);
    const back = theme.surface(ui.div(c).grow().hFull(), .well, 7, null);
    defer back.end();
    _ = back.content.row().p(1);
    for (f.options) |option| {
        ui.key(c, option);
        const on = !f.mixed and std.mem.eql(u8, f.value.string, option);
        const title = f.choiceTitle(option);
        const d = ui.div(c).sizeFull().control().tooltip(title, .{});
        const it = c.interact(d.index, .{ .focusable = true });
        c.addA11y(d.index, .radio_button, title, option, on, true);
        const active = theme.surface(d, if (it.pressed) .pressed else if (on) .active else .clear, 5, it);
        defer active.end();
        _ = active.content.center().clip().pt(if (it.pressed) 1 else 0);
        ui.text(c, title, theme.tint(colors.body, if (on) colors.active_text else if (it.hovered) colors.text else colors.quiet));
        if (try gestures.press(self, c, f, rev, it)) try gestures.finish(self, c, .{ .absolute = .{ .string = option } });
    }
}

fn menuTitle(f: Field, key: Str) Str {
    if (f.kind != .option) {
        for (f.rows) |row| if (std.mem.eql(u8, row.key, key)) return row.label;
        if (key.len == 0) return if (f.required) "请选择" else "无";
        return "对象已失效";
    }
    return f.choiceTitle(key);
}

/// A reference is a menu plus the way to its source. An asset can also
/// arrive as a file, from the menu's first row or dropped on the field.
pub fn connection(self: *Panel, c: *Ctx, f: Field, opts: Options, logic: bindings.Logic, identity: targets.Field) !void {
    const rev = opts.revision;
    const asset = std.mem.eql(u8, f.type_name, "asset");
    const importing = asset and opts.can_import and self.draft == null and f.targets.len == 1;
    const box = ui.div(c).grow().h(32).row().itemsCenter().gap(4);
    defer box.end();
    if (importing) {
        c.acceptDrop(box.index);
        if (c.dropAt(box.index)) |drop| if (drop.urls.len != 0) {
            if (try inspector.filePath(c.alloc(), drop.urls[0])) |path| {
                gestures.cancelControl(self);
                self.event = .{ .import = .{ .field = f, .revision = rev, .path = path } };
            }
        };
    }
    self.importing = importing;
    defer self.importing = false;
    try menu(self, c, f, rev, logic, identity);
    const id = if (!asset and !f.mixed and f.value == .integer) f.value.integer else 0;
    if (id != 0 and opts.can_open and self.draft == null) {
        ui.key(c, "source");
        if (theme.iconTarget(c, "arrow.up.right", c.print("打开来源 #{d}", .{id}), true, identity.open(c))) {
            const paths = try c.alloc().alloc(Str, f.targets.len);
            for (f.targets, paths) |target, *path| path.* = target.path;
            self.event = .{ .open = .{ .id = id, .revision = rev, .paths = paths } };
        }
    }
}

fn decorate(self: *Panel, c: *Ctx, source: ?bindings.Logic, key: Str) ?Str {
    if (key.len == 0) return null;
    const connections = (source orelse return null).connections orelse return null;
    const decorateRow = connections.decoration orelse return null;
    const info = decorateRow(connections.ptr, c.alloc(), key) catch return null;
    if (info.object.get("avatar")) |file| self.thumbnails.show(c, file.string);
    return if (info.object.get("description")) |desc| desc.string else null;
}

// Options and rows are in the same order. A single optional empty value
// can precede the object rows. Avoid a full key lookup per search hit.
fn titleAt(f: Field, i: usize) Str {
    if (f.kind == .option) return if (f.labels.len != 0) f.labels[i] else f.options[i];
    const offset = f.options.len - f.rows.len;
    return if (i < offset) "无" else f.rows[i - offset].label;
}

fn filterField(self: *Panel, c: *Ctx, identity: targets.Field) !void {
    const p = theme.palette(c);
    ui.key(c, "filter");
    const box = ui.div(c).wFull().h(36).px(5).pt(5);
    defer box.end();
    const face = theme.surface(ui.div(c).sizeFull(), .field, 6, null);
    defer face.end();
    _ = face.content.row().itemsCenter().gap(6).px(8).clip();
    ui.icon(c, "magnifyingglass", .{ .size = 12, .color = p.quiet });
    const start = c.a11y_items.items.len;
    const edit = ui.textField(c, &self.option_filter, .{
        .placeholder = "按名称或键查找",
        .width = .fill,
        .size = 13,
        .bare = true,
        .color = p.text,
        .placeholder_color = p.quiet,
        .caret_color = p.accent,
        .selection_color = p.accent.alpha(0.24),
        .select_all_on_focus = true,
    });
    for (c.a11y_items.items[start..]) |*item| {
        if (item.role == .text_field) item.target = identity.filter(c);
    }
    if (edit.focused) face.focus(false);
    if (edit.changed) try filter(self, c);
}

fn filter(self: *Panel, c: *Ctx) !void {
    const g = &self.gesture;
    const query = self.option_filter.text();
    g.filtered.clearRetainingCapacity();
    if (query.len != 0) {
        const needle = if (query[0] == '@' and query.len > 1) query[1..] else query;
        for (g.field.options, 0..) |key, i| {
            if (std.ascii.findIgnoreCase(key, needle) != null or std.ascii.findIgnoreCase(titleAt(g.field, i), query) != null)
                try g.filtered.append(self.arena.allocator(), i);
        }
    }
    g.menu_index = 0;
    g.reveal_option = true;
    c.changed = true;
}

// An open menu observes the current directory. Preserve the key under
// the keyboard cursor across reorders, never its previous row number.
// The revision used to commit still belongs to the original press.
fn refresh(self: *Panel, c: *Ctx, current: Field, revision: u64) !void {
    const g = &self.gesture;
    if (!std.mem.eql(i64, g.field.route, current.route))
        return gestures.invalidate(self, "候选来源已变化，请重新选择");
    g.menu_revision = revision;
    g.field.menu_stamp = current.menu_stamp;
    if (g.field.options.len == current.options.len and g.field.rows.len == current.rows.len and same: {
        for (g.field.rows, current.rows) |old, new| {
            if (!std.mem.eql(u8, old.key, new.key) or !std.mem.eql(u8, old.label, new.label)) break :same false;
        }
        break :same true;
    }) return;

    if (!current.mixed) {
        const selected = try current.menuKey(c.alloc());
        if (selected.len != 0) {
            for (current.options) |key| {
                if (std.mem.eql(u8, key, selected)) break;
            } else return gestures.invalidate(self, "所选对象已失效，请重新选择");
        }
    }
    const filtered = self.option_filter.text().len != 0;
    const count = if (filtered) g.filtered.items.len else g.field.options.len;
    const highlight: ?usize = if (g.menu_index < count) blk: {
        const previous = g.field.options[if (filtered) g.filtered.items[g.menu_index] else g.menu_index];
        for (current.options, 0..) |key, i| if (std.mem.eql(u8, key, previous)) break :blk i;
        return gestures.invalidate(self, "候选已失效，请重新选择");
    } else null;
    // current and the search buffer are independently owned. Avoid keeping
    // one full menu copy per intervening edit in a long-running gesture.
    _ = self.arena.reset(.retain_capacity);
    g.field = try current.snapshot(self.arena.allocator());
    g.filtered = .empty;
    try filter(self, c);
    // No automatic replacement when the highlighted item stopped matching.
    g.menu_index = if (filtered) g.filtered.items.len else current.options.len;
    if (highlight) |index| {
        if (!filtered) {
            g.menu_index = index;
        } else for (g.filtered.items, 0..) |candidate, i| {
            if (candidate == index) {
                g.menu_index = i;
                break;
            }
        }
    }
}

// Keep the key legible when a long name would push it out of a narrow
// inspector. The complete label remains available to hover and accessibility.
fn caption(c: *Ctx, title: Str, key: Str, style: ui.TextStyle) void {
    const id = c.peekId(null);
    const box = ui.div(c).grow().clip().row().itemsCenter();
    defer box.end();
    const separator = " · @";
    const split = title.len -| (key.len + separator.len);
    if (split == 0 or !std.mem.startsWith(u8, title[split..], separator) or !std.mem.endsWith(u8, title, key))
        return ui.text(c, title, style);
    const width = if (c.rects.get(id)) |rect| rect.w else 160;
    if (c.text.width(title, style) <= width) return ui.text(c, title, style);
    const detail = theme.tint(theme.palette(c).detail, style.color orelse theme.palette(c).text);
    var suffix = title[title.len - key.len - 1 ..];
    if (c.text.width(suffix, detail) > width and (std.unicode.utf8CountCodepoints(key) catch 0) == key.len) {
        var side = @min(key.len / 2, 12);
        while (side > 0) : (side -= 1) {
            suffix = c.print("@{s}…{s}", .{ key[0..side], key[key.len - side ..] });
            if (c.text.width(suffix, detail) <= width) break;
        }
    }
    const spare = width - @ceil(c.text.width(suffix, detail)) - 8;
    if (spare >= 16) {
        const left = ui.div(c).w(spare).clip();
        ui.text(c, title[0..split], style);
        left.end();
        _ = box.gap(6);
    }
    ui.text(c, suffix, detail);
}

pub fn menu(self: *Panel, c: *Ctx, field: Field, rev: u64, source: ?bindings.Logic, identity: targets.Field) !void {
    const colors = theme.palette(c);
    const d = ui.div(c).wFull().h(30).control();
    const it = c.interact(d.index, .{ .focusable = true });
    const opening = (it.pressed and c.input.pressed) or (it.clicked and !c.input.released);
    const active = self.gesture.mode == .menu and self.gesture.id == it.id;
    const resource = std.mem.eql(u8, field.type_name, "resource");
    const revision_changed = active and self.gesture.menu_revision != rev;
    var changed = active and source != null and (revision_changed or resource);
    const f = if (source) |logic| blk: {
        const stamp = if (opening or changed) try logic.menuStamp(c.alloc(), field) else null;
        if (changed and stamp != null and self.gesture.field.menu_stamp != null and
            std.mem.eql(u8, &stamp.?, &self.gesture.field.menu_stamp.?))
        {
            changed = false;
            self.gesture.menu_revision = rev;
            if (revision_changed) self.menu_reused += 1;
        }
        const prepared = if ((opening or changed) and self.draft == null) try logic.prepareRef(c.alloc(), field) else field;
        var resolved = try logic.linked(c.alloc(), prepared, opening or changed);
        if (opening or changed) self.menu_reads += 1;
        resolved.menu_stamp = stamp;
        break :blk resolved;
    } else field;
    const label = switch (f.local_issue) {
        .unset_parent => "请先选择上级",
        .mixed_parents => "上级选择不同",
        .missing_parent => "上级对象已删除",
        .no_source => "请先选择来源",
        .mixed_sources => "来源不同",
        .none => if (f.mixed) "多值" else blk: {
            const key = try f.menuKey(c.alloc());
            if (key.len != 0 or f.required or source == null) break :blk menuTitle(f, key);
            if (std.mem.eql(u8, f.type_name, "asset")) break :blk if (self.importing) "选择或导入文件" else "未选择";
            break :blk if (std.mem.eql(u8, f.type_name, "ref")) "未连接" else "无";
        },
    };
    c.addA11y(d.index, .menu_button, f.title, label, false, true);
    if (active) {
        if (!gestures.owns(self, it.id, f))
            gestures.invalidate(self, "候选来源已变化，请重新选择")
        else if (!self.gesture.field.sameSelection(f))
            gestures.invalidate(self, "选择已变化，请重新确认")
        else if (changed)
            try refresh(self, c, f, rev);
    }
    const opened = active and self.gesture.mode == .menu;
    const button = theme.surface(d, if (opened or it.pressed) .pressed else .button, 6, it);
    defer button.end();
    _ = button.content.row().px(8).gap(6).itemsCenter();
    const chosen = if (f.mixed) "" else try f.menuKey(c.alloc());
    const description = if (resource) decorate(self, c, source, chosen) else null;
    const tip = if (f.target.len == 0) label else c.print("{s}\n{s}", .{ label, f.target });
    _ = button.content.tooltip(if (description) |text| c.print("{s}\n{s}", .{ tip, text }) else tip, .{});
    const vacant = f.local_issue != .none or (source != null and !f.mixed and chosen.len == 0);
    caption(c, label, chosen, if (vacant) theme.tint(colors.body, colors.quiet) else colors.body);
    ui.icon(c, "chevron.up.chevron.down", .{ .size = 11, .color = colors.sub });
    if (!opened) {
        if (active) return;
        if (try gestures.press(self, c, f, rev, it)) {
            self.gesture.mode = .menu;
            self.gesture.menu_revision = self.gesture.revision;
            self.option_filter.clear();
            // The first layout estimates list height from the window.
            // Reapply once at the measured popup height, then allow scroll.
            self.gesture.reveal_option = true;
            const initial = self.gesture.field;
            const selected = try initial.menuKey(c.alloc());
            for (initial.options, 0..) |key, index| if (std.mem.eql(u8, key, selected)) {
                self.gesture.menu_index = index;
                break;
            };
            c.changed = true;
        }
        return;
    }
    const g = &self.gesture;
    const anchor = it.rect orelse return;
    const items = g.field.options;
    const veil = ui.div(c).fixed().sizeFull().layer(12).occlude();
    const outside = veil.interaction();
    veil.end();
    if (outside.clicked or c.input.key == .tab) {
        gestures.cancelControl(self);
        return;
    }
    const searchable = f.isKeyMenu() or items.len > 10;
    var lead: f32 = if (self.importing) 32 else 0;
    if (searchable) lead += 36;
    // Fit on the side with more room. Keep the active control visible,
    // including when a filtered list shrinks to a single row.
    const visible = if (self.option_filter.text().len == 0) items.len else g.filtered.items.len;
    const wanted = 10 + lead + @as(f32, @floatFromInt(std.math.clamp(visible, 1, 10))) * 28;
    const below = c.size.h - anchor.y - anchor.h - 10;
    const above = anchor.y - 10;
    const lower = wanted <= below or below >= above;
    const height = @min(wanted, @max(above, below));
    const width = @min(c.size.w - 12, @max(anchor.w, if (resource) @as(f32, 280) else if (searchable) @as(f32, 224) else 150));
    const x = @max(6, @min(anchor.x, c.size.w - width - 6));
    const y = if (lower) anchor.y + anchor.h + 4 else anchor.y - height - 4;
    // Loading a thumbnail adds a child to the menu button. Keep the
    // popup identity (and therefore the list scroll offset) stable.
    ui.key(c, "choices-popup");
    const popup = ui.div(c).fixed().offset(x, y).size(width, height).layer(13).occlude().shadowLg();
    const menu_face = theme.surface(popup, .panel, 8, null);
    defer menu_face.end();
    if (self.importing) {
        ui.key(c, "import");
        const cell = ui.div(c).wFull().h(32).pt(4).px(4);
        defer cell.end();
        const row = ui.div(c).row().wFull().h(28).itemsCenter().gap(8).px(8).rounded(5);
        defer row.end();
        const item = row.interaction();
        ui.access.describe(c, row.index, .{ .role = .option, .label = "导入文件…", .target = identity.import(c) });
        theme.row(row, item, false);
        ui.icon(c, "square.and.arrow.down", .{ .size = 12, .color = colors.accent });
        ui.text(c, "导入文件…", theme.tint(colors.body, colors.active_text));
        if (item.clicked) {
            self.event = .{ .import = .{ .field = g.field, .revision = g.revision } };
            self.gesture = .{};
            return;
        }
    }
    if (searchable) try filterField(self, c, identity);
    const filtered = self.option_filter.text().len != 0;
    const count = if (filtered) g.filtered.items.len else items.len;
    var scroll: ?f32 = if (g.reveal_option) @as(f32, @floatFromInt(g.menu_index -| 3)) * 28 else null;
    if (count == 0) {
        _ = menu_face.content.center();
        ui.text(c, "没有可选项", colors.detail);
        return;
    }
    if (c.input.key == .up or c.input.key == .down) {
        g.menu_index = if (g.menu_index >= count)
            (if (c.input.key == .up) count - 1 else 0)
        else
            (g.menu_index + if (c.input.key == .up) count - 1 else 1) % count;
        scroll = @as(f32, @floatFromInt(g.menu_index -| 3)) * 28;
        c.changed = true;
    }
    if ((c.input.key == .enter or it.clicked) and g.menu_index < count) {
        const idx = if (filtered) g.filtered.items[g.menu_index] else g.menu_index;
        try gestures.finish(self, c, .{ .absolute = try g.field.menuValue(items[idx]) });
        return;
    }
    if (g.reveal_option) {
        g.reveal_option = c.rects.get(c.peekId(null)) == null;
        if (g.reveal_option) c.changed = true;
    }
    var list = ui.list(c, .{ .row_height = 28, .count = count, .padding = .all(4), .scroll_to = scroll });
    defer list.end();
    while (list.next()) |idx| {
        const index = if (filtered) g.filtered.items[idx] else idx;
        const value = items[index];
        const title = titleAt(g.field, index);
        ui.key(c, value);
        const row = ui.div(c).row().wFull().h(28).itemsCenter().gap(8).px(8).rounded(5);
        defer row.end();
        const item = row.interaction();
        const on = !g.field.mixed and std.mem.eql(u8, value, try g.field.menuKey(c.alloc()));
        ui.access.describe(c, row.index, .{ .role = .option, .label = title, .selected = on, .target = try identity.option(c, g.field.target, value) });
        theme.row(row, item, idx == g.menu_index);
        const desc = if (resource) decorate(self, c, source, value) else null;
        _ = row.tooltip(if (desc) |text| c.print("{s}\n{s}", .{ title, text }) else title, .{});
        caption(c, title, value, theme.tint(colors.body, if (on) colors.active_text else colors.text));
        if (on) ui.icon(c, "checkmark", .{ .size = 12, .color = colors.accent });
        if (item.clicked) {
            try gestures.finish(self, c, .{ .absolute = try g.field.menuValue(value) });
            return;
        }
    }
}
