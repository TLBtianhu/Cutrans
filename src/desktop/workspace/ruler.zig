//! Where the playhead is and where it can go. A composition has no declared
//! length, so the ruler shows a page of time and turns it like a score. The
//! range belongs to the named view and never becomes part of the work.
const std = @import("std");
const ui = @import("nanoui").ui;
const ctl = @import("../controls.zig");
const T = @import("inspector").theme;
const Precision = @import("inspector").bindings.Precision;

const spans = [_]f64{ 1, 2, 5, 10, 30, 60, 120, 300, 600, 1800, 3600 };

/// Both the overview and the sound use this plot, including its gutters.
/// All coordinates are local to their NanoUI rectangle, measured in points.
pub const Axis = struct {
    first: f64,
    span: f64,
    pad: f64,
    width: f64,
    reverse: bool = false,
    logarithmic: bool = false,

    fn left(self: Axis) f64 {
        return if (self.reverse) self.first + self.span else self.first;
    }

    fn right(self: Axis) f64 {
        return if (self.reverse) self.first else self.first + self.span;
    }

    pub fn window(self: Axis, r: ui.Rect) ui.access.Plot {
        return .{
            .x = r.x + self.pad,
            .y = r.y,
            .w = self.width,
            .h = r.h,
            .mapping = if (self.logarithmic) .log else .linear,
            .a = self.left(),
            .b = self.right(),
        };
    }

    pub fn x(self: Axis, t: f64) f32 {
        const lo = self.first;
        const hi = lo + self.span;
        const value = std.math.clamp(t, lo, hi);
        const a = self.left();
        const b = self.right();
        const u = if (self.logarithmic) (@log(value) - @log(a)) / (@log(b) - @log(a)) else (value - a) / (b - a);
        return @floatCast(self.pad + self.width * u);
    }

    fn valueAt(self: Axis, u: f64) f64 {
        const a = self.left();
        const b = self.right();
        if (u <= 0) return a;
        if (u >= 1) return b;
        return if (self.logarithmic) @exp(@log(a) + (@log(b) - @log(a)) * u) else a + (b - a) * u;
    }

    pub fn time(self: Axis, point: f64) f64 {
        if (point <= self.pad) return self.left();
        if (point >= self.pad + self.width) return self.right();
        // An interior sample cannot turn a page, even when the high end
        // rounds to the next representable double. Labels round separately.
        const value = self.valueAt((point - self.pad) / self.width);
        return std.math.clamp(value, self.first, std.math.nextAfter(f64, self.first + self.span, self.first));
    }

    pub fn tick(self: Axis, i: usize) f64 {
        return self.valueAt(@as(f64, @floatFromInt(i)) / 50);
    }

    pub fn labelStep(self: Axis) usize {
        const min_width: f32 = if (@abs(self.first) + self.span >= 3600 or @round(self.first * 10) / 10 != self.first) 84 else 54;
        return if (self.width >= min_width * 10) 5 else if (self.width >= min_width * 5) 10 else 25;
    }

    pub fn step(self: Axis, it: ui.Interaction, c: *ui.Context, t: f64) ?f64 {
        if (it.a11y_step != 0) return t + @as(f64, @floatFromInt(it.a11y_step)) * self.span / 100;
        if (it.focused) {
            const step_size = (self.right() - self.left()) / 100;
            if (c.input.key == .left) return t - step_size;
            if (c.input.key == .right) return t + step_size;
            if (c.input.key == .home) return 0;
        }
        return null;
    }
};

pub const Ruler = struct {
    duration: f64 = 10,
    first: f64 = 0,
    dragging: bool = false,
    wheel: f32 = 0,
    monitor: ?ui.access.Plot = null,

    pub fn span(self: *const Ruler) f64 {
        return self.duration;
    }

    pub fn axis(self: *Ruler, _: f64, width: f32) Axis {
        const pad: f32 = if (width >= 40) 14 else 6;
        return .{ .first = self.first, .span = self.span(), .pad = pad, .width = @max(1, width - 2 * pad) };
    }

    /// Bindings choose the domain. A matching editor chooses the transform.
    /// Never reinterpret an unrelated or still-loading scale as this range.
    fn aligned(self: *Ruler, r: ui.Rect, follow: bool) Axis {
        var result = self.axis(0, r.w);
        if (!follow) return result;
        const p = self.monitor orelse return result;
        if (p.mapping == .pick or p.w <= 0) return result;
        if (p.a) |a| {
            const b = p.b.?;
            if (@min(a, b) != self.first or @max(a, b) != self.first + self.span()) return result;
            result.reverse = a > b;
            result.logarithmic = p.mapping == .log;
        }
        result.pad = p.x - r.x;
        result.width = p.w;
        return result;
    }

    /// Keep the playhead on screen without moving the page under a drag.
    pub fn settle(self: *Ruler, t: f64) void {
        const w = self.span();
        if (self.dragging) return;
        if (t < self.first or t >= self.first + w) {
            const page = @floor(t / w) * w;
            self.first = @max(-1e9, if (page > t) t else page);
        }
    }

    fn release(self: *Ruler, t: f64, next: f64, released: bool) ?f64 {
        self.dragging = false;
        if (!released) return null;
        // A final position change goes through Desk.move, which settles the
        // page after seeking. A stationary release must settle without a seek.
        if (next != t) return next;
        self.settle(t);
        return null;
    }

    pub fn zoomBy(self: *Ruler, t: f64, wider: bool) void {
        // Presets are shortcuts. A custom range survives observation and layout.
        var next = self.duration;
        if (wider) {
            for (spans) |candidate| if (candidate > self.duration) {
                next = candidate;
                break;
            };
        } else {
            for (spans) |candidate| if (candidate < self.duration) {
                next = candidate;
            };
        }
        if (next == self.duration) return;
        const at = std.math.clamp((t - self.first) / self.duration, 0, 1);
        self.duration = next;
        self.first = @max(-1e9, t - at * next);
        self.settle(t);
    }

    /// Paused positions may be finer than milliseconds. Keep human-sized
    /// clocks compact; accessibility and requests always keep the exact time.
    fn paused(t: f64) Precision {
        var precision = Precision.prefer(3);
        const x = @abs(t);
        precision.distinguish(x, 0);
        if (x > 1e9 or precision.decimals == null) return precision;
        while (precision.decimals.? < 6) {
            const scale = ([_]f64{ 1e3, 1e4, 1e5 })[precision.decimals.? - 3];
            if (@round(x * scale) / scale == x) break;
            precision.decimals = precision.decimals.? + 1;
        }
        return precision;
    }

    pub fn seconds(c: *ui.Context, t: f64) []const u8 {
        if (@abs(t) > 1e9 or (@abs(t) < 1e-9 and t != 0)) return c.print("{e} s", .{t});
        const x = @round(t * 1000) / 1000;
        return if (x == t) c.print("{d:.3} s", .{t}) else c.print("{d} s", .{t});
    }

    pub fn clock(c: *ui.Context, t: f64, precision: Precision) []const u8 {
        const sign: []const u8 = if (t < 0) "−" else "";
        const x = @abs(t);
        if (x > 1e9 or precision.decimals == null) return c.print("{s}{e}", .{ sign, x });
        var buffer: Precision.Buffer = undefined;
        const digits = precision.render(&buffer, x);
        // Split after rounding so 119.99999 at milliseconds reads 2:00.000.
        const point = std.mem.findScalar(u8, digits, '.') orelse digits.len;
        const whole = std.fmt.parseInt(u64, digits[0..point], 10) catch return c.print("{s}{s}", .{ sign, digits });
        if (whole < 60) return c.print("{s}{s}", .{ sign, digits });
        return c.print("{s}{d}:{d:0>2}{s}", .{ sign, whole / 60, whole % 60, digits[point..] });
    }

    pub fn live(c: *ui.Context, t: f64) []const u8 {
        return clock(c, t, Precision.prefer(3));
    }

    pub fn label(c: *ui.Context, t: f64, precise: bool) []const u8 {
        if (precise) return clock(c, t, paused(t));
        const short = @round(t * 1000) / 1000;
        if (@abs(short) < 60) return c.print("{d}", .{short});
        return clock(c, short, Precision.prefer(if (@round(short) == short) 0 else if (@round(short * 10) / 10 == short) 1 else 3));
    }

    /// Reading a range cannot change the view, even if the cursor is outside.
    pub fn rangeLabel(self: *Ruler, c: *ui.Context, _: f64) []const u8 {
        // A view supplied by another observer need not start on a zoom step.
        const lo = self.first;
        const hi = self.first + self.span();
        return c.print("播放尺 {d}–{d} s", .{ if (lo == 0) 0 else lo, if (hi == 0) 0 else hi });
    }

    /// Returns a new time while the pointer is held.
    pub fn show(self: *Ruler, c: *ui.Context, t: f64, playing: bool, follow: bool) ?f64 {
        const ink = T.palette(c);
        const box = ui.div(c).wFull().h(30).control().wheel().bg(ink.page).gradient(ink.page.mix(ink.dark, 0.38)).clip();
        defer box.end();
        c.node(box.index).layout_dependent = true;
        const it = c.interact(box.index, .{ .focusable = true });
        const first_item = c.a11y_items.items.len;
        c.adjustable(box.index, .{ .label = self.rangeLabel(c, t), .value = seconds(c, t) });
        for (c.a11y_items.items[first_item..]) |*item| item.target = ctl.target("transport", "ruler");
        const r = it.rect orelse return null;
        if (r.w < 40) return null;
        const plot = self.aligned(r, follow);
        const placed = plot.window(r);
        for (c.a11y_items.items[first_item..]) |*item| item.target.?.plot = placed.copy(c.alloc()) catch null;
        const cv = ui.canvas(c, .{ .width = .fill, .height = .fill });
        const cursor = plot.x(t);
        const color = if (playing) ink.accent else ink.selected;
        const lane = ui.Rect{ .x = @floatCast(plot.pad), .y = 28, .w = @floatCast(plot.width), .h = 2 };
        cv.rect(lane, ink.line, 0);
        if (cursor > lane.x)
            cv.rect(.{ .x = lane.x, .y = lane.y, .w = cursor - lane.x, .h = lane.h }, color.alpha(0.8), 0);
        if (it.focus_visible) _ = box.border(ink.accent);
        // Ten divisions read well at any span. Halve the labels when narrow.
        const every = plot.labelStep();
        for (0..51) |i| {
            const major = i % 5 == 0;
            if (!major and plot.width / 50 < 7) continue;
            const value = plot.tick(i);
            const x = plot.x(value);
            cv.line(.{ .x = x, .y = if (major) 18 else 23 }, .{ .x = x, .y = 28 }, .{ .color = ink.quiet.alpha(if (major) 0.78 else 0.38) });
            if (i % every != 0) continue;
            // Keep the playhead below the labels, including between ticks.
            if (i == 50) continue;
            const cell = ui.div(c).absolute().offset(x + 3, 2).size(80, 15);
            ui.text(c, label(c, value, false), .{ .size = 11.5, .weight = .medium, .tabular = true, .color = ink.sub });
            cell.end();
        }
        cv.line(.{ .x = cursor, .y = 20 }, .{ .x = cursor, .y = 30 }, .{ .width = 2, .color = color });
        cv.triangle(.{ .x = cursor - 5, .y = 17 }, .{ .x = cursor + 5, .y = 17 }, .{ .x = cursor, .y = 24 }, color, 7);
        if (it.hovered) {
            c.cursor = .resize_left_right;
            const scroll = c.input.scroll.y;
            if (scroll != 0) {
                self.wheel += scroll;
                if (@abs(self.wheel) >= 24) {
                    self.zoomBy(t, self.wheel < 0);
                    self.wheel = 0;
                    c.changed = true;
                }
            }
        }
        if (plot.step(it, c, t)) |next| return next;
        if (it.pressed and c.input.pressed) self.dragging = true;
        if (!self.dragging) return null;
        const next = plot.time(@as(f64, c.input.mouse.x) - r.x);
        if (!c.input.down) {
            const previous = self.first;
            const result = self.release(t, next, c.input.released);
            if (previous != self.first) c.changed = true;
            return result;
        }
        return if (next == t) null else next;
    }
};

test "a stationary release at the right boundary turns the page without seeking twice" {
    var r = Ruler{ .first = 0.014, .dragging = true };
    const end = r.first + r.span();
    r.settle(end);
    try std.testing.expectEqual(0.014, r.first);
    try std.testing.expectEqual(@as(?f64, null), r.release(end, end, true));
    try std.testing.expectEqual(10, r.first);
    r.dragging = true;
    try std.testing.expectEqual(@as(?f64, null), r.release(20, 20, false));
    try std.testing.expectEqual(10, r.first);
}

test "fractional pages own their left edge and all interior points" {
    for (spans) |span| {
        for ([_]f64{ 0, 0.014, 0.016, -0.016, 604790.00025, 999999999.999 }) |start| {
            const axis = Axis{ .first = start, .span = span, .pad = 14, .width = 722 };
            const end = start + span;
            try std.testing.expectEqual(start, axis.time(0));
            try std.testing.expectEqual(start, axis.time(14));
            try std.testing.expectEqual(end, axis.time(736));
            try std.testing.expectEqual(end, axis.time(740));
            const last = axis.time(std.math.nextAfter(f32, 736, 0));
            try std.testing.expect(last >= start and last < end);
            var prior = start;
            for (1..722) |i| {
                const t = axis.time(@floatFromInt(i + 14));
                try std.testing.expect(t >= prior and t < end);
                prior = t;
            }
        }
    }
}

test "zooming keeps the playhead in view and turning pages follows it" {
    var r = Ruler{};
    r.settle(36);
    try std.testing.expectEqual(30, r.first);
    r.zoomBy(36, true);
    try std.testing.expect(r.first <= 36 and 36 < r.first + r.span());
    for (0..20) |_| r.zoomBy(36, false);
    try std.testing.expectEqual(1, r.span());
    try std.testing.expect(r.first <= 36 and 36 <= r.first + 1);
    r.settle(-2.5);
    try std.testing.expectEqual(-3, r.first);
}

test "arbitrary view spans survive layout and zoom holds the anchor" {
    var r = Ruler{ .duration = 15.799, .first = 33 };
    const axis = r.axis(0, 1440);
    try std.testing.expectEqual(33, axis.first);
    try std.testing.expectEqual(15.799, r.span());
    const x = axis.x(36);
    r.zoomBy(36, false);
    try std.testing.expectEqual(10, r.span());
    try std.testing.expectApproxEqAbs(x, r.axis(36, 1440).x(36), 0.001);
    r.zoomBy(36, true);
    try std.testing.expectEqual(30, r.span());
}
