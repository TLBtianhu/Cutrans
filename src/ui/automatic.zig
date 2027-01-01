//! Default inspector layout for root fields, selected rows and actions.
const std = @import("std");
const ui = @import("nanoui").ui;
const inspector = @import("panel.zig");
const Panel = inspector.Panel;
const bindings = @import("bindings.zig");
const Field = bindings.Field;
const Ctx = ui.Context;
const Value = bindings.Value;
const Options = inspector.Options;
const theme = @import("theme.zig");
const layout = @import("layout.zig");

pub fn draw(self: *Panel, c: *Ctx, opts: Options, w: f32, h: f32, pad: f32, chrome_h: f32) !void {
    const colors = theme.palette(c);
    const a = c.alloc();
    const root = try bindings.panel(a, opts.source(), "", &.{});
    const selected = opts.selection;
    const details: []const Field = if (selected.keys.len != 0)
        try bindings.panel(a, opts.source(), selected.path, selected.keys)
    else
        &.{};
    const lists = blk: {
        var count: usize = 0;
        for (root) |f| if (f.kind == .list) {
            count += 1;
        };
        break :blk count;
    };
    if (opts.slot) |slot| {
        if (h > slot.height + 240) {
            const custom = ui.div(c).wFull().h(slot.height).clip();
            defer custom.end();
            if (try slot.draw(slot.ptr, c, selected)) |next| self.event = .{ .select = next };
        }
    }
    const width = w - 2 * pad - 2;
    var panels: std.ArrayList(Field) = .empty;
    if (lists != 0) {
        var selected_visible = false;
        for (root) |f| if (f.kind == .list) {
            if (std.mem.eql(u8, f.path, selected.path)) selected_visible = true;
            try panels.append(a, f);
        };
        // Keep an ancestor list available after selecting a nested row.
        if (!selected_visible and selected.path.len != 0 and selected.keys.len != 0) {
            if (try bindings.fieldAt(a, opts.source(), selected.path, "", &.{})) |nested| {
                if (nested.kind == .list) try panels.append(a, nested);
            }
        }
        for (details) |f| if (f.kind == .list) try panels.append(a, f);
    }
    var tallest: usize = 1;
    for (panels.items) |f| tallest = @max(tallest, f.count());
    const list_limit = std.math.clamp(@floor((h * 0.32 - 43) / 26), 1, 5);
    const list_h = inspector.listHeight(tallest, list_limit) + inspector.listExtra(width);
    // A pinned list must not consume the last row of a short panel.
    // Move it into the same virtual list as the fields and actions.
    const short = lists > 0 and h < chrome_h + list_h + 100;
    if (lists != 0 and !short) {
        const container = ui.div(c).wFull().h(list_h).px(pad).scrollY();
        defer container.end();
        for (panels.items) |f| try self.objects(c, f, opts, list_h, width);
    }

    const all = try a.alloc(Field, root.len + details.len);
    var len: usize = 0;
    for ([_][]const Field{ root, details }) |fields| {
        for (fields) |field| if (field.kind != .list) {
            all[len] = field;
            len += 1;
        };
    }
    const common_count = root.len - lists;
    const grouped = lists > 0 and common_count > 0;
    const with_details = grouped and len > common_count;
    if (lists != 0 and !grouped and !short) {
        const bar = ui.div(c).row().wFull().h(39).pt(3).px(pad).itemsCenter();
        const hint = if (selected.keys.len > 1) "批量编辑" else "参数";
        ui.text(c, hint, colors.body);
        ui.spacer(c);
        const count = c.print("已选 {d} 项", .{selected.keys.len});
        ui.text(c, count, theme.tint(colors.detail, colors.selected));
        bar.end();
    }
    const actions = if (opts.actions) |actions| actions else Value.null;
    const action_count: usize = if (actions == .object) actions.object.count() else 0;
    const field_count = len + @as(usize, @intFromBool(grouped)) + @as(usize, @intFromBool(with_details));
    if (len == 0 and action_count == 0 and !short) {
        const blank = ui.div(c).grow().wFull().center();
        ui.text(c, if (lists > 0 and selected.keys.len == 0) "选择一项以编辑参数" else "没有可编辑的参数", colors.body);
        blank.end();
    } else {
        ui.key(c, "parameters");
        self.body_scroll = c.peekId(null);
        const prefix = if (short) panels.items.len else 0;
        const row_h: f32 = if (short) list_h else if (width < 190) 54 else 32;
        var rows = ui.list(c, .{
            .count = prefix + field_count + action_count,
            .row_height = row_h,
            .gap = 9,
            .height = .fill,
            .overscan = 1,
            .padding = .{ .left = pad, .right = pad, .top = if (lists == 0) 14 else 1, .bottom = 10 },
        });
        defer rows.end();
        while (rows.next()) |position| {
            if (position < prefix) {
                try self.objects(c, panels.items[position], opts, list_h, width);
                continue;
            }
            const slot = if (row_h > 32) ui.div(c).wFull().h(row_h).justifyCenter() else null;
            defer if (slot) |box| box.end();
            const idx = position - prefix;
            if (idx >= field_count) {
                const name = actions.object.keys()[idx - field_count];
                ui.key(c, name);
                try self.action(c, opts, name, actions.object.get(name).?, null);
                continue;
            }
            // The headings scroll with their fields. A fixed root heading
            // would mislabel the selection after scrolling past the roots.
            if (grouped and (idx == 0 or idx == common_count + 1)) {
                const shared = idx == 0;
                ui.key(c, if (shared) "common" else "selection");
                const section = ui.div(c).row().wFull().h(32).gap(10).itemsCenter();
                defer section.end();
                const title = if (shared) "合成参数" else if (selected.keys.len > 1) "批量编辑" else "所选项参数";
                ui.text(c, title, colors.section);
                ui.div(c).wFull().h(1).bg(colors.line).end();
                if (!shared) {
                    ui.textf(c, theme.tint(colors.detail, colors.selected), "已选 {d} 项", .{selected.keys.len});
                }
                continue;
            }
            const offset: usize = if (!grouped) 0 else if (idx <= common_count) 1 else 2;
            const f = all[idx - offset];
            const style: layout.Control = switch (f.kind) {
                .number, .integer => if (f.min != null and f.max != null and f.display.style.len == 0)
                    std.meta.stringToEnum(layout.Control, opts.bounded) orelse .auto
                else
                    .auto,
                .option => if (opts.segments) |limit| if (f.options.len <= (if (width < 250) @min(limit, 2) else limit)) .segments else .menu else .auto,
                else => .auto,
            };
            try self.control(c, f, opts, style, width, false);
        }
    }
}
