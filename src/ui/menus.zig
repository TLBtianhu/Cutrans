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

pub fn menu(self: *Panel, c: *Ctx, field: Field, rev: u64, source: ?bindings.Logic, identity: targets.Field) !void {
    const colors = theme.palette(c);
    const d = ui.div(c).wFull().h(30).control();
    const it = c.interact(d.index, .{ .focusable = true });
    const opening = (it.pressed and c.input.pressed) or (it.clicked and !c.input.released);
    const f = if (source) |logic| blk: {
        const prepared = if (opening and self.draft == null) try logic.prepareRef(c.alloc(), field) else field;
        break :blk try logic.linked(c.alloc(), prepared, opening);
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
    const opened = gestures.owns(self, it.id, f) and self.gesture.mode == .menu;
    const button = theme.surface(d, if (opened or it.pressed) .pressed else .button, 6, it);
    defer button.end();
    _ = button.content.row().px(8).gap(6).itemsCenter();
    const resource = std.mem.eql(u8, f.type_name, "resource");
    if (resource and !f.mixed) {
        const selected = try f.menuKey(c.alloc());
        if (selected.len != 0) {
            const desc = decorate(self, c, source, selected);
            _ = button.content.tooltip(if (desc) |text| c.print("{s}\n{s}", .{ label, text }) else label, .{});
        }
    }
    const txt = ui.div(c).wFull().clip();
    const vacant = f.local_issue != .none or (source != null and !f.mixed and (try f.menuKey(c.alloc())).len == 0);
    ui.text(c, label, if (vacant) theme.tint(colors.body, colors.quiet) else colors.body);
    txt.end();
    ui.icon(c, "chevron.up.chevron.down", .{ .size = 11, .color = colors.sub });
    if (!opened) {
        if (try gestures.press(self, c, f, rev, it)) {
            self.gesture.mode = .menu;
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
    var scroll: ?f32 = if (g.reveal_option) @as(f32, @floatFromInt(g.menu_index -| 3)) * 28 else null;
    if (items.len > 0) {
        if (c.input.key == .up or c.input.key == .down) {
            g.menu_index = (g.menu_index + if (c.input.key == .up) items.len - 1 else 1) % items.len;
            scroll = @as(f32, @floatFromInt(g.menu_index -| 3)) * 28;
            c.changed = true;
        }
        if (c.input.key == .enter or it.clicked) {
            try gestures.finish(self, c, .{ .absolute = try g.field.menuValue(items[g.menu_index]) });
            return;
        }
    }
    const veil = ui.div(c).fixed().sizeFull().layer(12).occlude();
    const outside = veil.interaction();
    veil.end();
    if (outside.clicked or c.input.key == .tab) {
        gestures.cancelControl(self);
        return;
    }
    const lead: f32 = if (self.importing) 32 else 0;
    const height = @min(c.size.h - 12, 10 + lead + @as(f32, @floatFromInt(std.math.clamp(items.len, 1, 10))) * 28);
    const width = @min(c.size.w - 12, @max(anchor.w, if (resource) @as(f32, 260) else 150));
    const x = @max(6, @min(anchor.x, c.size.w - width - 6));
    const y = if (anchor.y + anchor.h + 4 + height <= c.size.h) anchor.y + anchor.h + 4 else @max(6, anchor.y - height - 4);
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
    if (items.len == 0) {
        _ = menu_face.content.center();
        ui.text(c, "没有可选项", colors.detail);
        return;
    }
    if (g.reveal_option) {
        g.reveal_option = c.rects.get(c.peekId(null)) == null;
        if (g.reveal_option) c.changed = true;
    }
    var list = ui.list(c, .{ .row_height = 28, .count = items.len, .padding = .all(4), .scroll_to = scroll });
    defer list.end();
    while (list.next()) |idx| {
        const value = items[idx];
        const title = menuTitle(g.field, value);
        ui.key(c, value);
        const row = ui.div(c).row().wFull().h(28).itemsCenter().gap(8).px(8).rounded(5);
        defer row.end();
        const item = row.interaction();
        const on = !g.field.mixed and std.mem.eql(u8, value, try g.field.menuKey(c.alloc()));
        ui.access.describe(c, row.index, .{ .role = .option, .label = title, .selected = on, .target = try identity.option(c, g.field.target, value) });
        theme.row(row, item, idx == g.menu_index);
        if (resource) {
            if (decorate(self, c, source, value)) |desc| _ = row.tooltip(desc, .{});
        }
        const name = ui.div(c).wFull().clip();
        ui.text(c, title, theme.tint(colors.body, if (on) colors.active_text else colors.text));
        name.end();
        if (on) ui.icon(c, "checkmark", .{ .size = 12, .color = colors.accent });
        if (item.clicked) {
            try gestures.finish(self, c, .{ .absolute = try g.field.menuValue(value) });
            return;
        }
    }
}
