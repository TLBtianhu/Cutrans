//! Desktop controls use the same raised and recessed surfaces as the inspector.
//! Activation, selection and keyboard focus are distinct states.
const ui = @import("nanoui").ui;
const theme = @import("inspector").theme;
const S = []const u8;

pub fn target(comptime scope: S, comptime action: S) ui.access.Target {
    return .{ .id = scope ++ "/" ++ action, .scope = scope, .action = action };
}

pub const Button = struct {
    icon: S = "",
    width: ?f32 = null,
    primary: bool = false,
    enabled: bool = true,
    identity: ?S = null,
    started: ?*bool = null,
    danger: bool = false,
    tab: bool = false,
    selected: bool = false,
    /// Things waiting behind this tab. Zero shows nothing.
    badge: usize = 0,
    target: ?ui.access.Target = null,
};

pub fn button(c: *ui.Context, label: S, options: Button) bool {
    const p = theme.palette(c);
    ui.key(c, options.identity orelse label);
    const box = ui.div(c).h(30).control();
    if (options.width) |width| _ = box.w(width);
    const it = if (options.enabled) c.interact(box.index, .{ .focusable = true }) else null;
    ui.access.describe(c, box.index, .{
        .label = label,
        .role = if (options.tab) .tab else .button,
        .selected = options.selected,
        .enabled = options.enabled,
        .target = options.target,
    });
    const down = if (it) |i| i.pressed else false;
    if (options.started) |out| out.* = down and c.input.pressed;
    const hot = if (it) |i| i.hovered or i.focus_visible else false;
    const lit = options.enabled and options.selected;
    const primary = options.enabled and options.primary and !options.danger and !down;
    const mat: theme.Material = if (down) .pressed else if (primary) .primary else if (options.tab) .clear else if (lit) .active else .button;
    const face = theme.surface(box, mat, 5, it);
    defer face.end();
    _ = face.content.row().center().gap(6).px(if (options.width == null) 10 else 3).pt(if (down) 1 else 0).clip();
    if (options.tab and lit and !primary) {
        ui.div(c).absolute().offset(0, if (down) 23 else 24).wFull().h(2).bg(p.accent).roundedFull().end();
    }
    const color = if (!options.enabled) p.quiet.alpha(0.65) else if (options.danger) p.error_text else if (primary) p.on_accent else if (lit) p.active_text else if (options.tab and !hot) p.sub else p.text;
    if (options.icon.len != 0)
        ui.icon(c, options.icon, .{ .size = 12, .weight = .semibold, .frame = 14, .color = color });
    ui.text(c, label, theme.tint(p.body, color));
    if (options.badge != 0) {
        const pill = ui.div(c).h(16).minW(16).px(4).roundedFull().center().bg(p.selected);
        ui.textf(c, .{ .size = 10.5, .weight = .bold, .tabular = true, .color = p.dark }, "{d}", .{options.badge});
        pill.end();
    }
    if (it != null and it.?.clicked) {
        c.changed = true;
        return true;
    }
    return false;
}

pub fn disclosure(c: *ui.Context, label: S, value: S, role: ui.access.Role, open: bool, identity: ui.access.Target) ui.Interaction {
    const p = theme.palette(c);
    const box = ui.div(c).h(27).control();
    const it = c.interact(box.index, .{ .focusable = true });
    ui.access.describe(c, box.index, .{ .role = role, .label = label, .value = value, .selected = open, .target = identity });
    const face = theme.surface(box, if (open) .active else .button, 6, it);
    defer face.end();
    _ = face.content.row().px(8).gap(5).itemsCenter().pt(if (it.pressed) 1 else 0);
    const color = if (open) p.active_text else p.text;
    ui.text(c, label, theme.tint(p.detail, color));
    ui.icon(c, if (open) "chevron.up" else "chevron.down", .{ .size = 9, .weight = .semibold, .color = color });
    return it;
}

pub fn field(c: *ui.Context, buffer: *ui.TextBuffer, prompt: S, icon: S, width: ?f32) ui.TextFieldResult {
    return fieldTarget(c, buffer, prompt, icon, width, null);
}

pub fn fieldTarget(c: *ui.Context, buffer: *ui.TextBuffer, prompt: S, icon: S, width: ?f32, identity: ?ui.access.Target) ui.TextFieldResult {
    const p = theme.palette(c);
    ui.key(c, prompt);
    const box = ui.div(c).h(32);
    _ = if (width) |w| box.w(w) else box.grow();
    const face = theme.surface(box, .field, 7, null);
    defer face.end();
    _ = face.content.row().itemsCenter().gap(7).px(9).clip();
    if (icon.len != 0) ui.icon(c, icon, .{ .size = 13, .frame = 14, .color = p.quiet });
    const start = c.a11y_items.items.len;
    const edit = ui.textField(c, buffer, .{
        .placeholder = prompt,
        .width = .fill,
        .size = 13,
        .bare = true,
        .color = p.text,
        .placeholder_color = p.quiet,
        .caret_color = p.accent,
        .selection_color = p.accent.alpha(0.24),
        .select_all_on_focus = true,
    });
    // Preserve the text field's own focus, selection and accessible value.
    if (identity) |id| {
        for (c.a11y_items.items[start..]) |*item| {
            if (item.role != .text_field) continue;
            item.target = id;
            break;
        }
    }
    if (edit.focused) face.focus(false);
    return edit;
}

/// Keep the two one-point lines together even inside a column with a gap.
pub fn divider(c: *ui.Context) void {
    const box = ui.div(c).h(2).wFull();
    theme.groove(c);
    box.end();
}

pub fn tile(c: *ui.Context, symbol: S, size: f32, lit: bool) void {
    const p = theme.palette(c);
    const face = theme.surface(ui.div(c).size(size, size), if (lit) .active else .well, size * 0.24, null);
    defer face.end();
    _ = face.content.center();
    ui.icon(c, symbol, .{ .size = size * 0.47, .weight = .medium, .color = if (lit) p.active_text else p.accent });
}

pub fn led(c: *ui.Context, color: ui.Color) void {
    ui.div(c).size(7, 7).roundedFull().bg(color).end();
}

pub fn row(c: *ui.Context, label: S, sub: S, on: bool, composition: ?i64, icon: S) bool {
    const ink = theme.palette(c);
    const d = ui.div(c).wFull().h(if (composition != null) 46 else 52).px(10).gap(9).row().itemsCenter().rounded(7).clip().control();
    defer d.end();
    const it = c.interact(d.index, .{ .focusable = true });
    ui.access.describe(c, d.index, .{
        .role = .row,
        .label = label,
        .value = sub,
        .selected = on,
        .hint = if (composition != null) "打开这份合成" else "返回已打开的空间",
        .target = if (composition) |id| .{ .id = c.print("composition/{d}", .{id}), .scope = "sidebar", .action = "openComposition" } else null,
    });
    _ = d.tooltip(c.print("{s} · {s}", .{ label, sub }), .{});
    theme.row(d, it, on);
    ui.icon(c, icon, .{ .frame = 17, .size = 15, .color = if (on) ink.accent else ink.quiet });
    const caption = ui.div(c).grow().gap(3).clip();
    ui.text(c, label, theme.tint(ink.body, if (on) ink.active_text else ink.text));
    ui.text(c, sub, ink.detail);
    caption.end();
    return it.clicked;
}

pub fn hint(c: *ui.Context, title: S, detail: S) void {
    const ink = theme.palette(c);
    const d = ui.div(c).wFull().grow().p(18).center().gap(10).clip();
    tile(c, "square.stack.3d.up", 50, false);
    ui.text(c, title, ink.title);
    ui.text(c, detail, ink.detail);
    d.end();
}
