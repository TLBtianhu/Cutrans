//! Device RGB drawing in logical points from the top left.
const ct = @import("cutrans");
const g = @import("graphics.zig");
pub const Line = g.Line;
const Board = @This();
canvas: ct.Canvas,
context: g.Context,
pub fn open(c: ct.Call) ?Board {
    var b = ct.Canvas.surface(c, .{ .context = null, .rect = g.brushRect, .line = g.brushLine }) orelse return null;
    if (b.width == 0 or b.height == 0 or b.width > 0x7fffffff / 4 / b.height) return null;
    const buffer = c.buffer(b.width * b.height * 4) orelse return null;
    const ctx = g.bitmap(buffer.bytes, b.width, b.height, false) orelse return null;
    b.brush.context = ctx;
    b.image = buffer.value;
    g.flip(ctx, @floatFromInt(b.height), b.k);
    b.panel(b.bounds(), 0, b.ink.background, 1, 0);
    return .{ .canvas = b, .context = ctx };
}
pub fn deinit(b: Board) void {
    g.release(b.context);
}
pub fn box(b: Board, x: f64, y: f64, w: f64, h: f64, rgb: u32, alpha: f64) void {
    b.canvas.panel(.{ .x = x, .y = y, .w = w, .h = h }, 0, rgb, alpha, 0);
}
pub fn text(b: Board, x: f64, y: f64, w: f64, size: f64, color: u32, s: []const u8) f64 {
    return g.label(b.context, null, s, x, y, size, color, 1, w);
}
pub fn clip(b: Board, r: ct.Canvas.Rect) void {
    g.save(b.context);
    g.clip(b.context, r);
}
pub fn restore(b: Board) void {
    g.restore(b.context);
}
pub const Path = struct {
    ctx: g.Context,
    down: bool = false,
    pub fn point(p: *Path, x: f64, y: f64) void {
        if (p.down) g.line(p.ctx, x, y) else g.move(p.ctx, x, y);
        p.down = true;
    }
    pub fn finish(p: *Path) void {
        if (p.down) g.stroke(p.ctx);
        p.down = false;
    }
};
pub fn path(b: Board, color: u32, alpha: f64, width: f64) Path {
    g.ink(b.context, color, alpha);
    g.pen(b.context, width);
    return .{ .ctx = b.context };
}
