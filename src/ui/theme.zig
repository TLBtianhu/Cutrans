//! Shared lighting and type for the desktop and inspector. Palette selection
//! belongs to the current view. Two windows can use different appearances.
const std = @import("std");
const ui = @import("nanoui").ui;
const C = ui.Color;

pub const Palette = struct {
    text: C,
    sub: C,
    quiet: C,
    selected: C,
    accent: C,
    active_text: C,
    on_accent: C,
    error_text: C,
    dark: C,
    page: C,
    bar: C,
    line: C,
    title: ui.TextStyle = .{ .size = 16, .weight = .semibold, .truncate = .ellipsis },
    section: ui.TextStyle = .{ .size = 13, .weight = .semibold, .truncate = .ellipsis },
    body: ui.TextStyle = .{ .size = 13, .weight = .medium, .truncate = .ellipsis },
    detail: ui.TextStyle = .{ .size = 12, .tabular = true, .truncate = .ellipsis },
    number: ui.TextStyle = .{ .size = 13, .weight = .semibold, .tabular = true, .truncate = .ellipsis },

    fn withType(colors: Palette) Palette {
        var p = colors;
        p.title.color = p.text;
        p.section.color = p.text;
        p.body.color = p.sub;
        p.detail.color = p.quiet;
        p.number.color = p.text;
        return p;
    }
};

const graphite = Palette.withType(.{
    .text = .hex(0xf6f7f8),
    .sub = .hex(0xd2d6db),
    .quiet = .hex(0xadb5c0),
    .selected = .hex(0xffba66),
    .accent = .hex(0x53daca),
    .active_text = .hex(0x91ece0),
    .on_accent = .hex(0x082826),
    .error_text = .hex(0xffa59a),
    .dark = .hex(0x141619),
    .page = .hex(0x202327),
    .bar = .hex(0x303339),
    .line = C.white.alpha(0.13),
});
const pearl = Palette.withType(.{
    .text = .hex(0x191d23),
    .sub = .hex(0x363f4a),
    .quiet = .hex(0x535f6d),
    .selected = .hex(0x9a4905),
    .accent = .hex(0x006e69),
    .active_text = .hex(0x005a56),
    .on_accent = .white,
    .error_text = .hex(0xa33125),
    .dark = .hex(0xe1e4e7),
    .page = .hex(0xf1f3f5),
    .bar = .hex(0xfafafb),
    .line = C.hex(0x202b3a).alpha(0.15),
});

pub fn palette(c: *const ui.Context) *const Palette {
    return if (c.theme.dark) &graphite else &pearl;
}

/// Modal sheets all use the same light-blocking layer and escape behavior.
pub fn dismissModal(c: *ui.Context) bool {
    const veil = ui.div(c).fixed().sizeFull().layer(8).occlude().bg(C.black.alpha(if (c.theme.dark) 0.46 else 0.24));
    const outside = veil.interaction();
    veil.end();
    return outside.clicked or c.input.key == .escape or c.shortcut(.{ .key = ui.Shortcut.escape });
}

/// The matte is a display preference of a single window. It is deliberately
/// independent of the appearance palette and never enters the media texture.
pub const Backdrop = enum {
    gray,
    checks,
    black,
    white,

    pub fn paint(self: Backdrop, cv: *ui.Canvas, area: ui.Rect, cell: f32) void {
        if (area.w <= 0 or area.h <= 0) return;
        cv.rect(area, switch (self) {
            .gray => .hex(0x808080),
            .checks => .hex(0xd4d4d4),
            .black => .black,
            .white => .white,
        }, 0);
        if (self != .checks) return;
        var y: f32 = 0;
        var odd = false;
        while (y < area.h) : (y += cell) {
            var x: f32 = if (odd) cell else 0;
            while (x < area.w) : (x += 2 * cell) {
                cv.rect(.{
                    .x = area.x + x,
                    .y = area.y + y,
                    .w = @min(area.w - x, cell),
                    .h = @min(area.h - y, cell),
                }, .hex(0xa4a4a4), 0);
            }
            odd = !odd;
        }
    }

    pub fn button(self: *Backdrop, c: *ui.Context, compact: bool, target: ui.access.Target) void {
        const labels = [_][]const u8{ "中性灰", "棋盘格", "黑色", "白色" };
        const label = labels[@backingInt(self.*)];
        const box = ui.div(c).size(if (compact) 32 else 75, 30).control();
        const it = c.interact(box.index, .{ .focusable = true });
        ui.access.describe(c, box.index, .{ .role = .button, .label = "切换衬底", .value = label, .target = target });
        _ = box.tooltip(c.print("预览衬底 · {s}，点击切换", .{label}), .{});
        const face = surface(box, .button, 7, it);
        defer face.end();
        _ = face.content.row().center().gap(5);
        const swatch = ui.div(c).size(16, 16).rounded(3).clip().border(palette(c).quiet.alpha(0.55));
        const cv = ui.canvas(c, .{ .width = .fill, .height = .fill });
        self.paint(cv, .{ .w = 16, .h = 16 }, 4);
        swatch.end();
        if (!compact) ui.text(c, label, palette(c).body);
        if (it.clicked) {
            self.* = @fromBackingInt(@intCast((@as(usize, @backingInt(self.*)) + 1) % labels.len));
            c.changed = true;
        }
    }
};

/// Menus, tooltips and scrollbars come from the toolkit with its own greys.
/// Give them this palette, so one window never mixes two.
pub fn adopt(c: *ui.Context) void {
    const p = palette(c);
    const f = Finishes.of(c);
    c.theme.surface = f.panel.top;
    c.theme.surface_hover = f.panel.top.mix(p.accent, 0.14);
    c.theme.text = p.text;
    c.theme.muted = p.quiet;
    c.theme.border = f.button.edge;
    c.theme.accent = p.accent;
}

pub fn tint(style: ui.TextStyle, col: C) ui.TextStyle {
    var s = style;
    s.color = col;
    return s;
}

pub const Material = enum { panel, button, pressed, field, well, active, primary, switch_on, clear };

/// One contour around a shallow, continuous wash. The edge stays uniform
/// even on a tall inspector or a wide strip of controls.
const Finish = struct {
    edge: C,
    top: C,
    bottom: C,

    fn make(edge: u24, top: u24, bottom: u24) Finish {
        return .{ .edge = .hex(edge), .top = .hex(top), .bottom = .hex(bottom) };
    }
};

const Finishes = struct {
    panel: Finish,
    button: Finish,
    pressed: Finish,
    field: Finish,
    well: Finish,
    active: Finish,
    primary: Finish,
    knob: Finish,
    thumb: Finish,
    lift: ui.Shadow,
    depth: ui.Shadow,

    fn of(c: *const ui.Context) *const Finishes {
        return if (c.theme.dark) &night else &day;
    }
};
const night = Finishes{
    .panel = .make(0x393d43, 0x282b30, 0x24272b),
    .button = .make(0x565b62, 0x41464d, 0x383c43),
    .pressed = .make(0x111316, 0x1a1d21, 0x22262b),
    .field = .make(0x3a3f45, 0x191c20, 0x1c1f23),
    .well = .make(0x363b41, 0x14171a, 0x171a1e),
    .active = .make(0x3c706a, 0x244c49, 0x204441),
    .primary = .make(0x67d6c7, 0x58d7c7, 0x49c9bb),
    .knob = .make(0x777e85, 0x525960, 0x3b4049),
    .thumb = .make(0xe3e7eb, 0xfcfdff, 0xd5dce1),
    .lift = .{ .color = C.black.alpha(0.25), .blur = 1.4, .y = 1 },
    .depth = .{ .color = C.black.alpha(0.20), .blur = 6, .y = 2, .spread = -1 },
};
const day = Finishes{
    .panel = .make(0xcbd0d5, 0xf9fafb, 0xf4f5f7),
    .button = .make(0xc1c7cf, 0xffffff, 0xf3f5f7),
    .pressed = .make(0xb5bdc6, 0xd5dbe1, 0xdde2e7),
    .field = .make(0xc3c9d1, 0xfafbfc, 0xffffff),
    .well = .make(0xc9ced4, 0xeff1f3, 0xf5f6f7),
    .active = .make(0x9acbc5, 0xd7eee9, 0xcfe9e4),
    .primary = .make(0x006560, 0x007772, 0x006b67),
    .knob = .make(0x9ba4ae, 0xffffff, 0xd4d9de),
    .thumb = .make(0xc8ced4, 0xffffff, 0xeff1f4),
    .lift = .{ .color = C.hex(0x263548).alpha(0.12), .blur = 1.5, .y = 1 },
    .depth = .{ .color = C.hex(0x263548).alpha(0.11), .blur = 6, .y = 2, .spread = -1 },
};

pub const Surface = struct {
    rim: ui.Div,
    content: ui.Div,

    pub fn end(self: Surface) void {
        self.content.end();
        self.rim.end();
    }

    pub fn focus(self: Surface, invalid: bool) void {
        const c = self.rim.c;
        const p = palette(c);
        const color = if (invalid) p.error_text else p.accent;
        _ = self.rim.border(color).borderW(1.5);
    }
};

fn hover(c: *ui.Context, it: ui.Interaction) f32 {
    const target: f32 = if (it.hovered and !it.pressed) 1 else 0;
    return if (c.reduced_motion or it.pressed) target else c.animate(it.id, 0x534b494e, target, 24);
}

/// Takes ownership of an open Div. Put children in the returned content
/// and end the Surface once. Insets are exactly one point in every state.
pub fn surface(d: ui.Div, material: Material, radius: f32, interaction: ?ui.Interaction) Surface {
    const c = d.c;
    const p = palette(c);
    const f = Finishes.of(c);
    const held = if (interaction) |it| it.pressed else false;
    const amount = if (interaction) |it| hover(c, it) else 0;
    const m: Material = if (held and (material == .button or material == .active or material == .clear)) .pressed else material;
    const corner = switch (m) {
        .button, .field, .well, .pressed, .primary, .active, .clear => @min(radius, 5),
        .panel => @min(radius, 8),
        .switch_on => radius,
    };
    _ = d.p(1).rounded(corner);
    const face = ui.div(c).sizeFull().rounded(@max(0, corner - 1));
    const result = Surface{ .rim = d, .content = face };
    const finish: ?*const Finish = switch (m) {
        .panel => &f.panel,
        .button => &f.button,
        .pressed => &f.pressed,
        .field => &f.field,
        .well => &f.well,
        .active => &f.active,
        .primary, .switch_on => &f.primary,
        .clear => null,
    };
    if (finish) |style| {
        const strong = m == .primary or m == .switch_on;
        const light = if (c.theme.dark) C.white else if (strong) C.black else p.accent;
        const tint_amount = amount * 0.07;
        _ = d.bg(style.top.mix(light, tint_amount))
            .gradient(style.bottom.mix(light, tint_amount))
            .border(style.edge.mix(p.accent, amount * 0.55));
        switch (m) {
            .panel => if (c.node(d.index).style.shadow == null) {
                _ = d.shadow(f.depth);
            },
            .button, .primary => _ = d.shadow(f.lift),
            else => {},
        }
    } else if (amount > 0) {
        _ = d.bg(p.quiet.alpha(0.14 * amount));
    }
    if (interaction) |it| {
        if (it.focus_visible and (m == .primary or m == .switch_on)) {
            _ = face.border(p.on_accent).borderW(1.5);
        } else if (it.focus_visible or (held and m == .field)) result.focus(false);
    }
    return result;
}

/// Apply to an existing toolbar without changing its layout or hit area.
pub fn chrome(d: ui.Div) ui.Div {
    const p = palette(d.c);
    return d.bg(p.bar).gradient(p.bar.mix(p.dark, 0.22));
}

pub fn groove(c: *ui.Context) void {
    ui.div(c).wFull().h(1).bg(palette(c).line).end();
    ui.div(c).wFull().h(1).bg(C.black.alpha(if (c.theme.dark) 0.12 else 0.025)).end();
}

pub fn row(d: ui.Div, it: ?ui.Interaction, on: bool) void {
    rowTint(d, it, on, palette(d.c).accent);
}

pub fn rowTint(d: ui.Div, it: ?ui.Interaction, on: bool, ink: C) void {
    const p = palette(d.c);
    const amount = if (it) |interaction| hover(d.c, interaction) else 0;
    const pressed = if (it) |interaction| interaction.pressed else false;
    if (on) {
        const strength: f32 = if (d.c.theme.dark) 0.15 else 0.11;
        _ = d.bg(ink.alpha(if (pressed) 0.25 else strength + amount * 0.06));
        // Absolute children start at the padded content origin. Keep the
        // selection stripe in the gutter so the label never moves.
        const pad = d.c.node(d.index).style.padding.left;
        const mark = ui.div(d.c).absolute().offset(1 - pad, 0).w(2.5).hFull().py(5);
        ui.div(d.c).sizeFull().roundedFull().bg(ink).end();
        mark.end();
    } else if (pressed) {
        _ = d.bg(ink.alpha(0.22));
    } else if (amount > 0) {
        _ = d.bg(p.quiet.alpha(0.12 * amount));
    }
    if (it) |interaction| {
        if (interaction.focus_visible) _ = d.border(p.accent);
    }
}

pub fn iconButton(c: *ui.Context, symbol: []const u8, tip: []const u8, enabled: bool) bool {
    return iconTarget(c, symbol, tip, enabled, null);
}

pub fn iconTarget(c: *ui.Context, symbol: []const u8, tip: []const u8, enabled: bool, target: ?ui.access.Target) bool {
    const it = iconInteraction(c, symbol, tip, enabled, target) orelse return false;
    return it.clicked;
}

pub fn iconInteraction(c: *ui.Context, symbol: []const u8, tip: []const u8, enabled: bool, target: ?ui.access.Target) ?ui.Interaction {
    const p = palette(c);
    const d = ui.div(c).size(26, 26).rounded(6).control();
    const it = if (enabled) c.interact(d.index, .{ .focusable = true }) else null;
    ui.access.describe(c, d.index, .{ .role = .button, .label = tip, .enabled = enabled, .target = target });
    _ = d.tooltip(tip, .{});
    const pressed = it != null and it.?.pressed;
    const hot = it != null and it.?.hovered;
    const face = surface(d, if (hot) .button else .clear, 6, it);
    defer face.end();
    _ = face.content.center().pt(if (pressed) 1 else 0);
    ui.icon(c, symbol, .{ .size = 13, .weight = .medium, .color = if (!enabled) p.quiet.alpha(0.42) else if (hot) p.text else p.sub });
    return it;
}

/// Undo one parameter. It only exists while there is something to undo, so
/// it can afford the accent of a changed value.
pub fn resetInteraction(c: *ui.Context, tip: []const u8, target: ?ui.access.Target) ?ui.Interaction {
    const p = palette(c);
    const d = ui.div(c).size(22, 26).rounded(6).control();
    const it = c.interact(d.index, .{ .focusable = true });
    ui.access.describe(c, d.index, .{ .role = .button, .label = tip, .enabled = true, .target = target });
    _ = d.tooltip(tip, .{});
    const face = surface(d, if (it.hovered) .button else .clear, 6, it);
    defer face.end();
    _ = face.content.center().pt(if (it.pressed) 1 else 0);
    ui.icon(c, "arrow.counterclockwise", .{ .size = 11, .weight = .semibold, .color = if (it.hovered) p.text else p.selected });
    return it;
}

/// Small circular raised part used by switches, sliders and the rotary dial.
fn cap(d: ui.Div, finish: *const Finish) ui.Div {
    return d.roundedFull().bg(finish.top).gradient(finish.bottom).border(finish.edge).borderW(0.75).shadow(Finishes.of(d.c).lift);
}

fn dialPoint(fraction: f32, radius: f32) ui.Point {
    const angle = (0.75 + fraction * 1.5) * std.math.pi;
    return .{ .x = 13.5 + @cos(angle) * radius, .y = 13.5 + @sin(angle) * radius };
}

/// The 270° scale stays fixed. The pointer and the end of the illuminated
/// arc share an angle even when the value lies between two tick marks.
pub fn knob(c: *ui.Context, value: f32, mixed: bool, held: bool) void {
    const p = palette(c);
    const f = Finishes.of(c);
    const box = ui.div(c).size(27, 27);
    defer box.end();
    const y: f32 = if (held) 5 else 4.5;
    cap(ui.div(c).absolute().offset(4.5, y).size(18, 18), &f.knob).end();
    const cv = ui.canvas(c, .{ .width = .{ .px = 27 }, .height = .{ .px = 27 } });
    const steps = 32;
    var prev = dialPoint(0, 11.55);
    for (1..steps + 1) |i| {
        const t = @as(f32, @floatFromInt(i)) / steps;
        const end = dialPoint(t, 11.55);
        if (mixed) {
            if (i % 2 == 0) cv.circle(end, 1.05, p.selected);
        } else {
            const on = t <= value;
            cv.line(prev, end, .{ .width = 2, .color = if (on) p.accent else p.dark.mix(p.quiet, 0.42) });
            if (!on and value > t - @as(f32, 1) / steps) {
                cv.line(prev, dialPoint(value, 11.55), .{ .width = 2, .color = p.accent });
            }
        }
        prev = end;
    }
    if (mixed) {
        cv.line(.{ .x = 10.8, .y = y + 9 }, .{ .x = 16.2, .y = y + 9 }, .{ .width = 1.5, .color = p.text });
    } else {
        cv.circle(dialPoint(value, 11.55), 1.25, p.accent);
        const tip = dialPoint(value, 6);
        cv.line(.{ .x = 13.5, .y = y + 9 }, .{ .x = tip.x, .y = tip.y + y - 4.5 }, .{ .width = 1.8, .color = if (held) p.active_text else p.text });
    }
}

/// Draw inside the field's content area. Both the neutral mark and thumb
/// stay inside the bevel when the value reaches either end of its range.
pub fn slider(c: *ui.Context, it: ui.Interaction, pad: f32, value: f32, neutral: f32, explicit: bool) void {
    const r = it.rect orelse return;
    const width = r.w - 18;
    if (width <= 0) return;
    const p = palette(c);
    const track = ui.div(c).absolute().offset(8 - pad, 24.5).size(width, 2.5).roundedFull();
    defer track.end();
    _ = track.bg(p.quiet.alpha(0.30));
    const x = width * value;
    const base = width * neutral;
    if (x != base) {
        ui.div(c).absolute().offset(@min(base, x), 0).size(@abs(x - base), 2.5)
            .roundedFull().bg(p.accent).end();
    }
    if (neutral > 0 and neutral < 1 and @abs(x - base) > 4) {
        ui.div(c).absolute().offset(base - 0.5, -1).size(1, 4.5).roundedFull().bg(p.quiet).end();
    }
    if (explicit or it.pressed or it.hovered or it.focus_visible) {
        const size: f32 = if (it.pressed) 8 else 7;
        const d = ui.div(c).absolute().offset(x - size / 2, 1.25 - size / 2).size(size, size);
        const thumb = cap(d, &Finishes.of(c).thumb);
        if (!c.theme.dark or it.pressed) _ = thumb.border(p.accent).borderW(0.8);
        thumb.end();
    } else {
        ui.div(c).absolute().offset(x - 1.75, -0.5).size(3.5, 3.5).roundedFull().bg(p.accent).end();
    }
}

pub fn toggle(c: *ui.Context, it: ui.Interaction, on: bool, mixed: bool) void {
    const f = Finishes.of(c);
    const rail = surface(ui.div(c).size(37, 22), if (on) .switch_on else .pressed, 11, it);
    defer rail.end();
    _ = rail.rim.roundedFull();
    const target: f32 = if (mixed) 0.5 else if (on) 1 else 0;
    const t = if (c.reduced_motion) target else c.animate(it.id, 0x53575443, target, 30);
    const width: f32 = if (it.pressed) 18 else 16;
    const thumb = cap(ui.div(c).absolute().offset(2 + t * (31 - width), 2).size(width, 16), &f.thumb);
    defer thumb.end();
    if (mixed) ui.div(c).absolute().offset(width * 0.5 - 4, 7).size(8, 2).roundedFull().bg(pearl.selected).end();
}
