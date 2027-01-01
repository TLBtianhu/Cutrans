//! One editor drawing, in logical points. The host owns the returned image.
//! Use only during ct_draw. Pointer helpers need no drawing or allocation.
const ct = @import("Cutrans.zig");
const std = @import("std");
const abi = ct.abi;
const Canvas = @This();

pub const Point = abi.CTPoint;
pub const Rect = abi.CTRect;
pub const Ink = abi.CTInk;
pub const Brush = abi.CTBrush;

w: f64,
h: f64,
k: f64,
ink: Ink,
width: usize,
height: usize,
image: ct.Value,
pixels: []u8,
brush: Brush,

/// Create an opaque RGBA8 editor image filled with the current background.
pub fn init(c: ct.Call) ?Canvas {
    var b: abi.CTCanvas = undefined;
    if (abi.ct_canvas(c.raw, &b) == 0) return null;
    return wrap(b);
}

/// A vector backend receives points. Return the backend's own image from ct_draw.
pub fn surface(c: ct.Call, brush: Brush) ?Canvas {
    if (brush.rect == null or brush.line == null) return null;
    return wrap(abi.ct_surface(c.raw, brush));
}

fn wrap(b: abi.CTCanvas) Canvas {
    return .{
        .w = b.w,
        .h = b.h,
        .k = b.k,
        .ink = b.ink,
        .width = b.width,
        .height = b.height,
        .image = b.image,
        .pixels = if (b.pixels == null) &.{} else b.pixels[0 .. b.width * b.height * 4],
        .brush = b.brush,
    };
}

// The generated primitives mutate only pixel storage or the brush context.
// Keep their pointer and count arguments local to this module.
fn drawing(b: *const Canvas) abi.CTCanvas {
    return .{
        .w = b.w,
        .h = b.h,
        .k = b.k,
        .ink = b.ink,
        .width = b.width,
        .height = b.height,
        .image = b.image,
        .pixels = if (b.pixels.len == 0) null else b.pixels.ptr,
        .brush = b.brush,
    };
}

pub fn bounds(b: *const Canvas) Rect {
    return .{ .w = b.w, .h = b.h };
}

/// Optional per-drawing pointer targets. Rectangles use the same logical points as drawing.
pub fn targets(b: *const Canvas, c: ct.Call) ?Targets {
    return .{
        .call = c,
        .rows = c.array() orelse return null,
        .image = b.image,
        .scale = b.k,
        .width = @floatFromInt(b.width),
        .height = @floatFromInt(b.height),
    };
}

pub const Target = struct {
    key: ct.String,
    action: ct.String,
    rect: Rect,
    label: ?ct.String = null,
    unit: ?ct.String = null,
    value: ct.Value = null,
};

pub const Targets = struct {
    call: ct.Call,
    rows: ct.Value,
    image: ct.Value,
    scale: f64,
    width: f64,
    height: f64,

    /// Clip to the image. Skip invisible targets. The visible center must hit the action.
    pub fn add(self: Targets, target: Target) bool {
        const c = self.call;
        const r = target.rect;
        if (!(r.w > 0 and r.h > 0)) return false;
        const left = r.x * self.scale;
        const top = r.y * self.scale;
        const right = (r.x + r.w) * self.scale;
        const bottom = (r.y + r.h) * self.scale;
        for ([_]f64{ left, top, right, bottom }) |v| {
            if (!std.math.isFinite(v)) return false;
        }
        const x = @max(0, left);
        const y = @max(0, top);
        const w = @min(self.width, right) - x;
        const h = @min(self.height, bottom) - y;
        if (w <= 0 or h <= 0) return true;
        const row = c.object() orelse return false;
        if (!c.putText(row, "key", target.key) or !c.putText(row, "action", target.action)) return false;
        if (!c.putNumber(row, "x", x) or !c.putNumber(row, "y", y) or
            !c.putNumber(row, "w", w) or !c.putNumber(row, "h", h)) return false;
        if (target.label) |label| {
            if (!c.putText(row, "label", label)) return false;
        }
        if (target.unit) |unit| {
            if (!c.putText(row, "unit", unit)) return false;
        }
        if (target.value) |value| c.put(row, "value", value);
        c.append(self.rows, row);
        return true;
    }

    /// For a vector backend or an editor returning av, pass the completed output.
    pub fn withOutput(self: Targets, value: ct.Value) ct.Value {
        const c = self.call;
        const reply = c.object() orelse return null;
        c.put(reply, "output", value orelse return null);
        c.put(reply, "targets", self.rows);
        return reply;
    }

    pub fn output(self: Targets) ct.Value {
        return self.withOutput(self.image);
    }

    /// Publish the drawing's actual geometry together with its image and targets.
    pub fn withPlot(self: Targets, region: Plot) ct.Value {
        const reply = self.output() orelse return null;
        self.call.put(reply, "plot", region.value(self.call) orelse return null);
        return reply;
    }
};

pub fn panel(b: *const Canvas, r: Rect, radius: f64, rgb: u32, opacity: f64, border: f64) void {
    var d = b.drawing();
    abi.ct_panel(&d, r, radius, rgb, opacity, border);
}

pub fn stroke(b: *const Canvas, from: Point, to: Point, rgb: u32, opacity: f64, width: f64) void {
    var d = b.drawing();
    abi.ct_stroke(&d, from, to, rgb, opacity, width);
}

pub fn curve(b: *const Canvas, points: []const Point, rgb: u32, width: f64) void {
    var d = b.drawing();
    abi.ct_curve(&d, points.ptr, points.len, rgb, width);
}

pub fn plot(b: *const Canvas, x: f64, step: f64, y: []const f32, base: f64, rgb: u32, width: f64, shade: f64) void {
    var d = b.drawing();
    abi.ct_plot(&d, x, step, y.ptr, y.len, base, rgb, width, shade);
}

pub fn selection(b: *const Canvas, r: Rect) void {
    var d = b.drawing();
    abi.ct_selection(&d, r);
}

pub fn note(b: *const Canvas, r: Rect, rgb: u32, opacity: f64, selected: bool) void {
    var d = b.drawing();
    abi.ct_note(&d, r, rgb, opacity, @intFromBool(selected));
}

pub fn node(b: *const Canvas, p: Point, radius: f64, selected: bool) void {
    var d = b.drawing();
    abi.ct_node(&d, p, radius, @intFromBool(selected));
}

pub fn tick(b: *const Canvas, r: Rect, x: f64, major: bool) void {
    var d = b.drawing();
    abi.ct_tick(&d, r, x, @intFromBool(major));
}

pub fn tickAt(b: *const Canvas, r: Rect, axis: Axis, value: f64, direction: enum { x, y }, major: bool) void {
    var d = b.drawing();
    abi.ct_tick_at(&d, r, axis.raw(), value, @intFromBool(direction == .y), @intFromBool(major));
}

pub fn grid(b: *const Canvas, r: Rect, origin: Point, dx: f64, dy: f64) void {
    var d = b.drawing();
    abi.ct_grid(&d, r, origin, dx, dy);
}

pub fn ruler(b: *const Canvas, r: Rect, origin: f64, step: f64, major: u32) void {
    var d = b.drawing();
    abi.ct_ruler(&d, r, origin, step, major);
}

pub fn labelFit(next: *f64, end: f64, left: f64, width: f64, gap: f64) bool {
    return abi.ct_label_fit(next, end, left, width, gap) != 0;
}

/// Convert an event from observation pixels into the drawing's point space.
pub fn point(c: ct.Call, event: ct.Value) Point {
    return abi.ct_point(c.raw, event);
}

pub fn hitRect(p: Point, r: Rect) bool {
    return abi.ct_hit_rect(p, r) != 0;
}

pub fn hitNode(p: Point, center: Point, radius: f64) bool {
    return abi.ct_hit_node(p, center, radius) != 0;
}

/// Ties go to the last drawn node.
pub fn hitNodes(p: Point, points: []const Point, radius: f64) ?usize {
    const i = abi.ct_hit_nodes(p, points.ptr, points.len, radius);
    return if (i < 0) null else @intCast(i);
}

pub fn segmentDistance(p: Point, from: Point, to: Point) f64 {
    return abi.ct_segment_distance(p, from, to);
}

/// First vertex of the closest segment within tolerance.
pub fn hitCurve(p: Point, points: []const Point, tolerance: f64) ?usize {
    const i = abi.ct_hit_curve(p, points.ptr, points.len, tolerance);
    return if (i < 0) null else @intCast(i);
}

/// Both the value interval and the point interval can run backwards.
pub const Axis = struct {
    a: f64,
    b: f64,
    start: f64,
    end: f64,
    logarithmic: bool = false,

    fn raw(self: Axis) abi.CTAxis {
        return .{
            .a = self.a,
            .b = self.b,
            .start = self.start,
            .end = self.end,
            .logarithmic = @intFromBool(self.logarithmic),
        };
    }

    pub fn map(self: Axis, value: f64) f64 {
        return abi.ct_map(self.raw(), value);
    }

    pub fn unmap(self: Axis, pos: f64) f64 {
        return abi.ct_unmap(self.raw(), pos);
    }
};

/// A drawing's effective rectangle in logical points. The horizontal axis
/// runs from a at the left to b at the right. A pick surface has no inverse.
pub const Plot = struct {
    pub const Mapping = enum { linear, log, pick };
    rect: Rect,
    mapping: Mapping = .linear,
    a: f64 = 0,
    b: f64 = 1,

    pub fn axis(self: Plot) ?Axis {
        if (self.mapping == .pick) return null;
        return .{ .a = self.a, .b = self.b, .start = self.rect.x, .end = self.rect.x + self.rect.w, .logarithmic = self.mapping == .log };
    }

    /// The event carries the exact observed plot throughout this gesture.
    pub fn read(c: ct.Call, event: ct.Value) ?Plot {
        const region = c.get(event, "plot") orelse return null;
        const k = c.scale();
        const kind: Mapping = if (c.matches(region, "mapping", "linear")) .linear else if (c.matches(region, "mapping", "log")) .log else if (c.matches(region, "mapping", "pick")) .pick else return null;
        return .{
            .rect = .{
                .x = c.number(region, "x") / k,
                .y = c.number(region, "y") / k,
                .w = c.number(region, "w") / k,
                .h = c.number(region, "h") / k,
            },
            .mapping = kind,
            .a = if (kind == .pick) 0 else c.number(region, "a"),
            .b = if (kind == .pick) 1 else c.number(region, "b"),
        };
    }

    /// Serialize for ct_draw. Only the rectangle changes units, never a or b.
    pub fn value(self: Plot, c: ct.Call) ct.Value {
        const r = self.rect;
        const k = c.scale();
        const width = c.number(c.request(), "width");
        const height = c.number(c.request(), "height");
        if (!(r.x >= 0 and r.y >= 0 and r.w > 0 and r.h > 0 and r.x + r.w <= width / k and r.y + r.h <= height / k)) return null;
        const result = c.object() orelse return null;
        if (!c.putNumber(result, "x", r.x * k) or !c.putNumber(result, "y", r.y * k) or
            !c.putNumber(result, "w", @min(r.w * k, width - r.x * k)) or
            !c.putNumber(result, "h", @min(r.h * k, height - r.y * k)) or
            !c.putText(result, "mapping", @tagName(self.mapping))) return null;
        if (self.mapping != .pick) {
            if (!std.math.isFinite(self.a) or !std.math.isFinite(self.b) or self.a == self.b) return null;
            if (self.mapping == .log and !(self.a > 0 and self.b > 0)) return null;
            if (!c.putNumber(result, "a", self.a) or !c.putNumber(result, "b", self.b)) return null;
        }
        return result;
    }
};

/// Visible interval in seconds, owned by the view.
pub const TimeRange = struct {
    first: f64,
    span: f64,

    /// Read the resolved value of a binding, never an instance descriptor.
    pub fn read(c: ct.Call, bound: ct.Value) TimeRange {
        return .{ .first = c.number(bound, "first"), .span = c.number(bound, "span") };
    }

    /// Build a replacement for a binding in a copied editor view.
    pub fn value(self: TimeRange, c: ct.Call) ct.Value {
        const v = c.object() orelse return null;
        if (!c.putNumber(v, "first", self.first) or !c.putNumber(v, "span", self.span)) return null;
        return v;
    }

    pub fn zoom(self: TimeRange, anchor: f64, span: f64) TimeRange {
        const v = abi.ct_time_zoom(self.raw(), anchor, span);
        return .{ .first = v.first, .span = v.span };
    }

    pub fn pan(self: TimeRange, dt: f64) TimeRange {
        const v = abi.ct_time_pan(self.raw(), dt);
        return .{ .first = v.first, .span = v.span };
    }

    /// Capture the result of picking the exact axis shown at pointer down.
    /// A caller can add other gesture fields, e.g. for drag-to-pan.
    pub fn beginSeek(c: ct.Call, reply: ct.Value, t: f64) ct.Value {
        const g = c.object() orelse return null;
        if (!c.putNumber(g, "seekTo", t)) return null;
        c.put(reply, "gesture", g);
        return reply;
    }

    /// Publish a named-view position only when releasing a captured seek.
    pub fn endSeek(c: ct.Call, reply: ct.Value, event: ct.Value, gesture: ct.Value) ct.Value {
        if (!c.matches(event, "phase", "up")) return reply;
        const t = c.get(gesture, "seekTo") orelse return reply;
        const position = c.object() orelse return null;
        c.put(position, "t", t);
        c.put(reply, "position", position);
        return reply;
    }

    fn raw(self: TimeRange) abi.CTTimeRange {
        return .{ .first = self.first, .span = self.span };
    }

    pub fn fit(self: TimeRange, first: f64, until: f64) TimeRange {
        const v = abi.ct_time_fit(self.raw(), first, until);
        return .{ .first = v.first, .span = v.span };
    }

    pub fn page(self: TimeRange, t: f64) TimeRange {
        const v = abi.ct_time_page(self.raw(), t);
        return .{ .first = v.first, .span = v.span };
    }

    pub fn axis(self: TimeRange, r: Rect) Axis {
        const a = abi.ct_time_axis(self.raw(), r);
        return .{ .a = a.a, .b = a.b, .start = a.start, .end = a.end };
    }
};
