//! Color well, hue and alpha controls. Each drag previews and commits through the panel gesture.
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
const gestures = @import("gestures.zig");

fn rgbaColor(x: [4]f32) ui.Color {
    const n: u24 = @as(u24, @intFromFloat(@round(x[0] * 255))) << 16 | @as(u24, @intFromFloat(@round(x[1] * 255))) << 8 | @as(u24, @intFromFloat(@round(x[2] * 255)));
    return ui.Color.hex(n).alpha(x[3]);
}

/// The open color well. Hue survives a trip through grey or black, which a
/// hexadecimal value alone cannot remember.
pub const Color = struct {
    id: u64 = 0,
    part: enum { none, plane, hue, alpha } = .none,
    h: f32 = 0,
    s: f32 = 0,
    v: f32 = 0,
    a: f32 = 1,
    text: [9]u8 = undefined,
    len: usize = 0,

    fn parse(value: Str) ?[4]f32 {
        if (value.len != 7 and value.len != 9 or value[0] != '#') return null;
        const n = std.fmt.parseInt(u32, value[1..], 16) catch return null;
        const rgba = if (value.len == 9) n else n << 8 | 255;
        var out: [4]f32 = undefined;
        for (&out, 0..) |*x, i| x.* = @as(f32, @floatFromInt((rgba >> @intCast(24 - 8 * i)) & 255)) / 255;
        return out;
    }

    fn rgb(h: f32, s: f32, v: f32) [3]f32 {
        var out: [3]f32 = undefined;
        for (&out, [_]f32{ 0, 4, 2 }) |*x, shift| {
            const k = @mod(h * 6 + shift, 6);
            x.* = v * (1 - s + s * std.math.clamp(@abs(k - 3) - 1, 0, 1));
        }
        return out;
    }

    fn load(self: *Color, value: Str) void {
        if (std.mem.eql(u8, self.text[0..self.len], value)) return;
        const c = parse(value) orelse return;
        const high = @max(c[0], c[1], c[2]);
        const low = @min(c[0], c[1], c[2]);
        const d = high - low;
        if (d > 0) {
            const h = if (high == c[0]) @mod((c[1] - c[2]) / d, 6) else if (high == c[1]) (c[2] - c[0]) / d + 2 else (c[0] - c[1]) / d + 4;
            self.h = h / 6;
        }
        if (high > 0) self.s = d / high;
        self.v = high;
        self.a = c[3];
        self.len = value.len;
        @memcpy(self.text[0..value.len], value);
    }

    fn store(self: *Color) Str {
        const c = rgb(self.h, self.s, self.v);
        var b: [4]u8 = undefined;
        for (b[0..3], c) |*x, y| x.* = @intFromFloat(@round(y * 255));
        b[3] = @intFromFloat(@round(self.a * 255));
        const n: usize = if (self.len == 9) 4 else 3;
        self.text[0] = '#';
        const hex = "0123456789ABCDEF";
        for (b[0..n], 0..) |x, i| {
            self.text[1 + 2 * i] = hex[x >> 4];
            self.text[2 + 2 * i] = hex[x & 15];
        }
        return self.text[0..self.len];
    }
};

pub fn swatch(self: *Panel, c: *Ctx, f: Field, rev: u64) !void {
    const colors = theme.palette(c);
    const value = f.value.string;
    const d = ui.div(c).size(32, 32).control().tooltip("选取颜色", .{});
    const it = c.interact(d.index, .{ .focusable = true });
    const id = it.id;
    c.addA11y(d.index, .button, c.print("{s}色板", .{f.title}), value, self.color.id == id, true);
    const k = &self.color;
    if (it.clicked) {
        k.id = if (k.id == id) 0 else id;
        k.part = .none;
        c.changed = true;
    }
    const well = theme.surface(d, .field, 6, it);
    {
        defer well.end();
        _ = well.content.p(4);
        const chip = ui.div(c).sizeFull().rounded(3).clip();
        defer chip.end();
        if (Color.parse(value)) |x| {
            if (x[3] < 1) {
                const board = ui.canvas(c, .{ .width = .{ .px = 22 }, .height = .{ .px = 22 } });
                for (0..16) |i| {
                    const px: f32 = @floatFromInt(i % 4);
                    const py: f32 = @floatFromInt(i / 4);
                    const lit = (i % 4 + i / 4) % 2 == 0;
                    board.rect(.{ .x = px * 5.5, .y = py * 5.5, .w = 5.5, .h = 5.5 }, if (lit) .hex(0xd4d8df) else .hex(0x8d95a2), 0);
                }
                board.rect(.{ .x = 0, .y = 0, .w = 22, .h = 22 }, rgbaColor(x), 0);
            } else _ = chip.bg(rgbaColor(x));
        } else ui.icon(c, "questionmark", .{ .size = 11, .color = colors.quiet });
    }
    if (k.id != id) return;
    if (k.part == .none) k.load(value);
    if (Color.parse(value) == null) {
        k.id = 0;
        return;
    }
    const anchor = it.rect orelse return;
    const veil = ui.div(c).fixed().sizeFull().layer(12).occlude();
    const outside = veil.interaction();
    veil.end();
    if (k.part == .none and (outside.clicked or c.input.key == .tab or c.input.key == .escape)) {
        k.id = 0;
        c.changed = true;
        return;
    }
    const span: f32 = 200;
    const plane_h: f32 = 128;
    const alpha = k.len == 9;
    const height: f32 = 24 + plane_h + 10 + 14 + @as(f32, if (alpha) 24 else 0) + 2;
    const x = @max(6, @min(anchor.x, c.size.w - span - 30));
    const y = if (anchor.y + anchor.h + 4 + height <= c.size.h) anchor.y + anchor.h + 4 else @max(6, anchor.y - height - 4);
    const popup = ui.div(c).fixed().offset(x, y).size(span + 24, height).layer(13).occlude().shadowLg();
    const face = theme.surface(popup, .panel, 9, null);
    defer face.end();
    _ = face.content.p(11).gap(10);
    var moved = false;
    {
        const plane = ui.div(c).size(span, plane_h).rounded(4).clip().control();
        defer plane.end();
        const hit = c.interact(plane.index, .{});
        const w = 50;
        const h = 32;
        const px = try c.alloc().alloc(u8, w * h * 4);
        for (0..h) |row| for (0..w) |col| {
            const rgb = Color.rgb(k.h, @as(f32, @floatFromInt(col)) / (w - 1), 1 - @as(f32, @floatFromInt(row)) / (h - 1));
            const o = (row * w + col) * 4;
            for (0..3) |i| px[o + i] = @intFromFloat(@round(rgb[2 - i] * 255));
            px[o + 3] = 255;
        };
        ui.texture(c, .{ .width = .{ .px = span }, .height = .{ .px = plane_h } }, .{ .width = w, .height = h, .bgra = px }, .{ 0, 0, 1, 1 }, 1);
        if (try track(self, c, f, rev, id, .plane, hit)) |p| {
            k.s = p.x;
            k.v = 1 - p.y;
            moved = true;
        }
        const now = Color.rgb(k.h, k.s, k.v);
        const dot = ui.div(c).absolute().offset(k.s * span - 6, (1 - k.v) * plane_h - 6).size(12, 12).roundedFull();
        _ = dot.bg(rgbaColor(.{ now[0], now[1], now[2], 1 })).border(.white).borderW(2).shadow(.{ .color = ui.Color.black.alpha(0.5), .blur = 3, .y = 1 });
        dot.end();
    }
    for ([_]@TypeOf(k.part){ .hue, .alpha }) |part| {
        if (part == .alpha and !alpha) continue;
        ui.key(c, @tagName(part));
        const rail = ui.div(c).size(span, 14).rounded(7).clip().control();
        defer rail.end();
        const hit = c.interact(rail.index, .{});
        const w = 72;
        const px = try c.alloc().alloc(u8, w * 4);
        const solid = Color.rgb(k.h, k.s, k.v);
        for (0..w) |col| {
            const t = @as(f32, @floatFromInt(col)) / (w - 1);
            const rgb = if (part == .hue) Color.rgb(t, 1, 1) else blk: {
                var mixed: [3]f32 = undefined;
                for (&mixed, solid) |*m, v| m.* = 0.42 + (v - 0.42) * t;
                break :blk mixed;
            };
            for (0..3) |i| px[col * 4 + i] = @intFromFloat(@round(rgb[2 - i] * 255));
            px[col * 4 + 3] = 255;
        }
        ui.texture(c, .{ .width = .{ .px = span }, .height = .{ .px = 14 } }, .{ .width = w, .height = 1, .bgra = px }, .{ 0, 0, 1, 1 }, 1);
        if (try track(self, c, f, rev, id, part, hit)) |p| {
            if (part == .hue) k.h = @min(p.x, 0.9999) else k.a = p.x;
            moved = true;
        }
        const at = (if (part == .hue) k.h else k.a) * (span - 14);
        const dot = ui.div(c).absolute().offset(at + 1, 1).size(12, 12).roundedFull();
        _ = dot.border(.white).borderW(2.5).shadow(.{ .color = ui.Color.black.alpha(0.55), .blur = 3, .y = 1 });
        dot.end();
    }
    if (k.part == .none) return;
    const next = Value{ .string = try c.alloc().dupe(u8, k.store()) };
    if (c.input.released) {
        k.part = .none;
        // Several strokes on one well stay separate undo steps.
        try gestures.finish(self, c, .{ .absolute = next });
    } else if (!c.input.down) {
        k.part = .none;
        gestures.cancelControl(self);
    } else if (moved) {
        const patches = try self.gesture.field.patches(c.alloc(), .{ .absolute = next });
        self.event = .{ .preview = .{ .revision = self.gesture.revision, .patches = patches } };
    }
}

/// The pointer as a fraction of the pressed part, clamped to its edges.
fn track(self: *Panel, c: *Ctx, f: Field, rev: u64, id: u64, part: @FieldType(Color, "part"), it: ui.Interaction) !?ui.Point {
    const k = &self.color;
    if (it.pressed and c.input.pressed) {
        try gestures.start(self, c, id, f, rev, .drag);
        k.part = part;
    }
    if (k.part != part) return null;
    if (!gestures.owns(self, id, f)) {
        k.part = .none;
        return null;
    }
    const r = it.rect orelse return null;
    return .{
        .x = std.math.clamp((c.input.mouse.x - r.x) / r.w, 0, 1),
        .y = std.math.clamp((c.input.mouse.y - r.y) / r.h, 0, 1),
    };
}
