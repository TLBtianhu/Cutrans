//! Numeric drags and text fields share the same editor and validation on submission.
const std = @import("std");
const ui = @import("nanoui").ui;
const inspector = @import("panel.zig");
const Panel = inspector.Panel;
const bindings = @import("bindings.zig");
const Field = bindings.Field;
const Ctx = ui.Context;
const Value = bindings.Value;
const Str = bindings.Str;
const theme = @import("theme.zig");
const layout = @import("layout.zig");
const gestures = @import("gestures.zig");
const color = @import("color.zig");

fn numeric(v: Value) f128 {
    return switch (v) {
        .float => |x| x,
        .integer => |x| @floatFromInt(x),
        else => unreachable,
    };
}

pub fn number(self: *Panel, c: *Ctx, f: Field, rev: u64, compact: bool, style: layout.Control, unit_in_label: bool) !void {
    const colors = theme.palette(c);
    const pref = if (style == .auto) std.meta.stringToEnum(layout.Control, f.display.style) orelse .number else style;
    const bounded = f.min != null and f.max != null and f.max.? > f.min.?;
    const knob = bounded and pref == .knob;
    const slider = bounded and pref == .slider;
    ui.key(c, "value");
    const d = ui.div(c).wFull().h(32).control();
    const id = c.node(d.index).id;
    if (gestures.owns(self, id, f) and self.gesture.mode == .text) {
        try editor(self, c, d, 1);
        return;
    }
    const it = c.interact(d.index, .{ .focusable = true });
    if (it.hovered or it.pressed) c.cursor = if (knob) .resize_up_down else .resize_left_right;
    if (it.pressed and c.input.pressed) try gestures.start(self, c, id, f, rev, .armed);
    const forward = c.input.key == .up or c.input.key == .right;
    const backward = c.input.key == .down or c.input.key == .left;
    const key_step: f64 = if (it.focused and forward) 1 else if (it.focused and backward) -1 else @floatFromInt(it.a11y_step);
    if (key_step != 0 and self.gesture.mode == .idle) {
        try gestures.start(self, c, id, f, rev, .armed);
        try gestures.finish(self, c, .{ .delta = key_step * if (f.kind == .integer) 1 else f.display.sensitivity });
    }
    if (it.clicked and !c.input.released) try gestures.start(self, c, id, f, rev, .armed);
    var value = try f.format(c.alloc());
    var delta: f64 = 0;
    if (gestures.owns(self, id, f)) {
        const g = &self.gesture;
        const dy: f32 = if (knob) g.last_y - c.input.mouse.y else 0;
        const dx = c.input.mouse.x - g.last_x + dy;
        g.last_x = c.input.mouse.x;
        g.last_y = c.input.mouse.y;
        g.displacement += dx;
        // Integrate each segment separately so pressing Shift during a
        // sweep changes precision without moving the value backwards.
        g.delta += dx * g.field.display.sensitivity * @as(f64, if (c.input.shift) 0.1 else 1);
        if (@abs(g.displacement) >= 2) g.mode = .drag;
        if (g.mode == .drag) {
            value = try g.field.previewFormat(c.alloc(), g.delta);
            delta = if (f.kind == .integer) @round(g.delta) else g.delta;
            if (c.input.released) {
                try gestures.finish(self, c, .{ .delta = g.delta });
            } else if (!c.input.down) {
                self.cancel();
            } else if (dx != 0) {
                const patches = try g.field.patches(c.alloc(), .{ .delta = g.delta });
                self.event = .{ .preview = .{ .revision = g.revision, .patches = patches } };
            }
        } else if (it.clicked) {
            g.mode = .text;
            const raw = if (f.mixed) "" else switch (g.field.value) {
                .float => |x| c.print("{d}", .{x}),
                .integer => |x| c.print("{d}", .{x}),
                else => unreachable,
            };
            self.input.set(raw);
            self.input.want_selection = .{ 0, raw.len };
            self.input.focus();
            c.changed = true;
        } else if (!c.input.down) gestures.cancelControl(self);
    }
    c.adjustable(d.index, .{ .label = f.title, .value = value });
    if (!it.pressed) _ = d.tooltip(if (knob) "上下拖动调整，按住 Shift 微调，单击输入数值" else "左右拖动调整，按住 Shift 微调，单击输入数值", .{});
    const surface = theme.surface(d, .field, 6, it);
    defer surface.end();
    const pad: f32 = if (unit_in_label) 5 else if (compact) 8 else 11;
    const has_track = !knob and bounded and (slider or style == .auto and !std.mem.eql(u8, f.display.style, "plain")) and !f.mixed;
    _ = surface.content.row().itemsCenter().px(pad).pb(if (has_track) 4 else 0).gap(4).clip();
    const position = if (bounded) ratio(f, delta) else 0;
    if (knob) theme.knob(c, position, f.mixed, it.pressed);
    if (f.changed() or delta != 0) ui.div(c).absolute().offset(2 - pad, 8).size(2.5, 14).bg(colors.selected).rounded(1.25).end();
    const label = ui.div(c).grow().clip();
    if (f.mixed and std.mem.eql(u8, value, "—")) {
        ui.text(c, "多值", theme.tint(colors.body, colors.selected));
    } else {
        const stop = if (f.unit.len != 0 and value.len > f.unit.len) value.len - f.unit.len - 1 else value.len;
        ui.text(c, value[0..stop], colors.number);
    }
    label.end();
    if (f.unit.len != 0 and !unit_in_label) ui.text(c, f.unit, colors.detail);
    if (has_track) {
        const base: f32 = if (f.neutral) |zero| placed(f, numeric(zero)) else 0;
        theme.slider(c, it, pad, position, base, slider);
    }
}

fn ratio(f: Field, delta: f64) f32 {
    const n = numeric(f.value);
    return placed(f, if (f.display.log) n * @exp(@as(f64, @floatCast(delta))) else n + delta);
}

/// Where a value sits on its track.
fn placed(f: Field, n: f128) f32 {
    const lo: f128 = f.min.?;
    const hi: f128 = f.max.?;
    if (!f.display.log) return @floatCast(std.math.clamp((n - lo) / (hi - lo), 0, 1));
    const first = @log(@as(f64, @floatCast(lo)));
    return @floatCast(std.math.clamp((@log(@as(f64, @floatCast(@max(n, lo)))) - first) / (@log(@as(f64, @floatCast(hi))) - first), 0, 1));
}

pub fn textBox(self: *Panel, c: *Ctx, f: Field, rev: u64, lines: f32) !void {
    const colors = theme.palette(c);
    if (f.isColor() and !f.mixed) {
        ui.key(c, "swatch");
        try color.swatch(self, c, f, rev);
    }
    ui.key(c, "value");
    const d = ui.div(c).sizeFull().control();
    const id = c.node(d.index).id;
    if (gestures.owns(self, id, f) and self.gesture.mode == .text) return editor(self, c, d, lines);
    const it = c.interact(d.index, .{ .focusable = true });
    if (it.hovered) c.cursor = .text;
    const raw = try f.format(c.alloc());
    const value = if (f.mixed) "内容不同" else if (raw.len == 0) "未填写" else raw;
    if (try gestures.press(self, c, f, rev, it)) {
        self.gesture.mode = .text;
        const start_value = if (self.gesture.field.mixed) "" else try self.gesture.field.format(c.alloc());
        self.input.set(start_value);
        self.input.want_selection = .{ 0, start_value.len };
        self.input.focus();
        c.changed = true;
    }
    c.addA11y(d.index, .text_field, f.title, value, false, true);
    _ = d.tooltip(value, .{});
    const surface = theme.surface(d, .field, 6, it);
    defer surface.end();
    var style = theme.tint(colors.body, if (f.mixed) colors.selected else if (raw.len > 0) colors.text else colors.quiet);
    if (lines > 1) {
        style.wrap = true;
        style.truncate = .none;
        _ = surface.content.px(9).py(6).clip();
    } else _ = surface.content.justifyCenter().px(9).clip();
    ui.text(c, value, style);
}

fn editor(self: *Panel, c: *Ctx, d: ui.Div, lines: f32) !void {
    const colors = theme.palette(c);
    const surface = theme.surface(d, .field, 6, null);
    defer surface.end();
    surface.focus(self.problem != null);
    if (self.input_held) {
        _ = surface.content.justifyCenter().px(9).clip();
        ui.text(c, self.input.text(), colors.body);
        return;
    }
    const placeholder: Str = if (self.gesture.field.kind == .text) "输入内容" else "输入数值";
    var submitted = false;
    var focused = false;
    // Focus requested in this very frame only shows in the next one.
    const opening = self.input.want_focus;
    if (lines > 1) {
        _ = surface.content.px(8).py(6).clip();
        const res = ui.textArea(c, &self.input, .{
            .placeholder = placeholder,
            .submit_on_return = true,
            .bare = true,
            .width = .fill,
            .min_lines = @intFromFloat(lines),
            .max_lines = @intFromFloat(lines),
            .size = 13,
            .color = colors.text,
            .caret_color = colors.accent,
            .selection_color = colors.accent.alpha(0.26),
        });
        if (res.changed) self.problem = null;
        submitted = res.submitted;
        focused = res.focused;
    } else {
        _ = surface.content.row().itemsCenter().px(8).clip();
        const res = ui.textField(c, &self.input, .{
            .placeholder = placeholder,
            .width = .fill,
            .size = 13,
            .weight = .medium,
            .bare = true,
            .color = colors.text,
            .caret_color = colors.accent,
            .selection_color = colors.accent.alpha(0.26),
            .placeholder_color = colors.quiet,
            .select_all_on_focus = true,
        });
        if (res.changed) self.problem = null;
        submitted = res.submitted;
        focused = res.focused;
    }
    if (submitted) {
        try submitText(self, c, true);
    } else if (!focused and !opening) gestures.cancelControl(self);
}

/// Enter keeps an invalid entry open for correction. Clicking elsewhere
/// accepts a valid entry, the way the value would read if it had stayed.
pub fn submitText(self: *Panel, c: *Ctx, stay: bool) !void {
    const keep = stay or self.draft != null;
    const val = self.gesture.field.parseInput(c.alloc(), self.input.text()) catch |err| {
        if (!keep) return gestures.cancelControl(self);
        self.input.focus();
        self.problem = if (err == error.OutOfRange) "超出参数范围，请重新输入" else switch (self.gesture.field.kind) {
            .integer => "请输入整数",
            .number => "请输入有效数值",
            else => "请检查输入的内容",
        };
        return;
    };
    gestures.finish(self, c, .{ .absolute = val }) catch |err| switch (err) {
        error.OutOfRange, error.InvalidValue => {
            if (!keep) return gestures.cancelControl(self);
            self.problem = if (err == error.OutOfRange) "超出参数范围，请重新输入" else "请输入有效数值";
        },
        else => return err,
    };
}

pub fn toggle(self: *Panel, c: *Ctx, f: Field, rev: u64) !void {
    const colors = theme.palette(c);
    const on = !f.mixed and f.value.bool;
    const d = ui.div(c).grow().hFull().row().itemsCenter().gap(8);
    defer d.end();
    const it = c.interact(d.index, .{ .focusable = true });
    c.addA11y(d.index, .switch_toggle, f.title, if (f.mixed) "多值" else "", on, true);
    if (try gestures.press(self, c, f, rev, it)) {
        const old = self.gesture.field;
        try gestures.finish(self, c, .{ .absolute = .{ .bool = old.mixed or !old.value.bool } });
    }
    theme.toggle(c, it, on, f.mixed);
    ui.text(c, if (f.mixed) "多值" else if (on) "开" else "关", theme.tint(colors.detail, if (on) colors.active_text else colors.quiet));
}
