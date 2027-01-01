//! Filter and virtualize the composition list. Groups only select which rows to show.
const std = @import("std");
const nui = @import("nanoui");
const ui = nui.ui;
const host = @import("session");
const j = host.j;
const inspector = @import("inspector");
const T = inspector.theme;
const library_ui = @import("../home/library.zig");
const kit = nui.kit;
const ctl = @import("../controls.zig");
const button = ctl.button;
const eq = j.eq;
const Desk = @import("../studio.zig").Desk;

pub fn draw(d: *Desk, c: *ui.Context, width: f32) !void {
    const ink = T.palette(c);
    const a = c.alloc();
    const rail = T.surface(ui.div(c).w(width).hFull(), .panel, 1, null);
    defer rail.end();
    _ = rail.content.p(11).gap(9).clip();
    const snapshot = try d.snapshot();
    const comps = try j.field(snapshot.value, "comps");
    const heading = ui.div(c).wFull().h(30).row().itemsCenter().gap(8);
    ui.text(c, "合成", ink.title);
    ui.textf(c, ink.detail, "{d}", .{comps.object.count()});
    ui.spacer(c);
    if (!d.trail.busy() and button(c, "新建", .{ .primary = true, .icon = "plus", .target = .{ .id = "composition/new", .scope = "sidebar", .action = "openCreate" } })) d.creating.show(c);
    heading.end();
    const search = ctl.fieldTarget(c, &d.filter, "查找合成", "magnifyingglass", width - 24, ctl.target("composition", "search"));
    const folders = (try j.field(snapshot.value, "folders")).object;
    var members: ?[]const j.V = null;
    if (folders.count() != 0) {
        if (folders.get(d.group.text())) |ids| members = try j.list(ids) else d.group.clear();
        const pick = ui.div(c).wFull().h(26).row().itemsCenter().gap(6).px(8).rounded(6).clip().control();
        const it = c.interact(pick.index, .{ .focusable = true });
        const name = if (members != null) d.group.text() else "全部分组";
        ui.access.describe(c, pick.index, .{ .role = .menu_button, .label = "分组", .value = name, .target = ctl.target("sidebar", "group") });
        T.row(pick, it, members != null);
        ui.icon(c, "folder", .{ .size = 12, .color = if (members != null) ink.accent else ink.quiet });
        const text = ui.div(c).grow().clip();
        ui.text(c, name, T.tint(ink.body, if (members != null) ink.active_text else ink.sub));
        text.end();
        ui.icon(c, "chevron.down", .{ .size = 9, .weight = .bold, .color = ink.quiet });
        pick.end();
        if (it.clicked) d.group_open = !d.group_open;
        if (d.group_open) {
            const items = try a.alloc(kit.MenuItem, folders.count() + 1);
            items[0] = .{ .label = "全部分组", .checked = members == null };
            for (items[1..], folders.keys(), folders.values()) |*item, key, ids| item.* = .{
                .label = key,
                .id = key,
                .shortcut = try a.print("{d}", .{(try j.list(ids)).len}),
                .checked = members != null and eq(key, d.group.text()),
            };
            if (kit.menu(c, "groups", &d.group_open, it.rect, items, .{ .width = width - 22 })) |i| {
                d.group.set(items[i].id);
                c.changed = true;
            }
        }
    }
    {
        // Keep the panel's frame cost proportional to the number of visible
        // rows. Only filtering requires visiting every composition.
        const entries = comps.object;
        const needle = d.filter.text();
        var matches: std.ArrayList(usize) = .empty;
        const filtered = needle.len != 0 or members != null;
        if (filtered) {
            for (entries.keys(), entries.values(), 0..) |key, comp, i| {
                if (members) |ids| {
                    const id = (try j.field(comp, "id")).integer;
                    for (ids) |v| {
                        if (v.integer == id) break;
                    } else continue;
                }
                const label = try a.print("{s}   ·   {s}", .{ key, try j.str(comp, "plugin") });
                if (std.ascii.findIgnoreCase(label, needle) != null or std.ascii.findIgnoreCase(try j.str(comp, "title"), needle) != null)
                    try matches.append(a, i);
            }
        }
        const count = if (!filtered) entries.count() else matches.items.len;
        if (filtered and count == 0) ui.text(c, "没有匹配的合成", ink.detail);
        ui.key(c, "compositions");
        const region = ui.div(c).sizeFull().clip();
        defer region.end();
        c.node(region.index).layout_dependent = true;
        const height = if (c.rects.get(c.node(region.index).id)) |r| r.h else 0;
        if (height == 0) d.reveal_active = true;
        const row_height = 46;
        const gap = 2;
        var offset: ?f32 = if (search.changed) 0 else null;
        if ((d.reveal_active or height < d.list_height) and height > 0 and !filtered and d.active != 0) {
            if (entries.getIndex(try j.key(a, d.active))) |index| {
                const bottom: f32 = @floatFromInt((row_height + gap) * index + row_height);
                const scroll = c.scroll.get(c.peekId(null)) orelse 0;
                // Shrinking the viewport keeps a visible selection on screen,
                // but does not undo a deliberate scroll to another position.
                if (d.reveal_active or (bottom <= scroll + d.list_height and bottom > scroll + height))
                    offset = @max(0, bottom - height);
            }
        }
        if (height > 0) d.reveal_active = false;
        d.list_height = height;
        var rows = ui.list(c, .{ .count = count, .row_height = row_height, .gap = gap, .scroll_to = offset });
        defer rows.end();
        while (rows.next()) |index| {
            const i = if (!filtered) index else matches.items[index];
            const key = entries.keys()[i];
            const comp = entries.values()[i];
            const plugin = try j.str(comp, "plugin");
            const label = try a.print("{s}   ·   {s}", .{ key, plugin });
            const icon = if (d.plugins().manifest(plugin)) |m| library_ui.symbol(d.plugins(), m) else "square.stack.3d.up";
            const id = try j.id(try j.field(comp, "id"));
            ui.key(c, key);
            const badge = d.cut.badge(d.space, id);
            const note = if (badge.len == 0) label else c.print("{s}{s}   ·   {s}", .{ key, badge, plugin });
            if (ctl.row(c, try j.str(comp, "title"), note, d.active == id, id, icon)) try d.select(id);
        }
    }
    if (d.active != 0 and !d.trail.busy()) {
        if (d.usage.active == d.active) d.usage.badge(c, width - 24);
        ctl.divider(c);
        const actions = ui.div(c).wFull().row().itemsCenter().gap(if (width < 210) 4 else 5);
        defer actions.end();
        if (button(c, "重命名", .{ .width = if (width < 210) 56 else 68, .target = ctl.target("composition", "rename") })) {
            const comp = try j.field(comps, try j.key(a, d.active));
            try d.dialog.prompt(.rename, "", "合成名称", try j.str(comp, "title"));
        }
        if (T.iconTarget(c, "plus.square.on.square", "复制一份", true, ctl.target("composition", "duplicate"))) {
            const comp = try j.field(comps, try j.key(a, d.active));
            try d.submit(c, "create", try j.obj(a, .{
                .space = j.string(d.space),
                .plugin = try j.field(comp, "plugin"),
                .title = j.string(try a.print("{s} 副本", .{try j.str(comp, "title")})),
                .values = try j.field(comp, "values"),
            }));
            return;
        }
        ui.spacer(c);
        if (button(c, "删除合成", .{ .width = if (width < 210) 64 else 76, .danger = true, .target = ctl.target("composition", "delete") })) {
            try d.submit(c, "delete", try j.obj(a, .{ .space = j.string(d.space), .id = j.int(d.active), .revision = j.int(d.currentRevision()) }));
        }
    }
}
