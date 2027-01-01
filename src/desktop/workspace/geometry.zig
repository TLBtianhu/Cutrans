//! One placement for the texture, its published plot and pointer samples.
//! Cropping by ancestors never changes this transform.
const std = @import("std");
const ui = @import("nanoui").ui;
const j = @import("session").j;
const Plot = ui.access.Plot;

pub const Image = struct {
    bounds: ui.Rect,
    width: f64,
    height: f64,

    pub fn init(rect: ui.Rect, w: u32, h: u32) Image {
        return .{ .bounds = rect, .width = @floatFromInt(w), .height = @floatFromInt(h) };
    }

    pub fn sourceX(self: Image, x: f64) f64 {
        return (x - self.bounds.x) * self.width / self.bounds.w;
    }

    pub fn sourceY(self: Image, y: f64) f64 {
        return (y - self.bounds.y) * self.height / self.bounds.h;
    }

    // The editor response has already passed the draw-result validator.
    fn scalar(v: j.V, key: j.S) f64 {
        const n = j.get(v, key).?;
        return switch (n) {
            .float => n.float,
            .integer => @floatFromInt(n.integer),
            else => unreachable,
        };
    }

    pub fn window(self: Image, value: j.V) Plot {
        const mapping = j.get(value, "mapping").?.string;
        const pick = j.eq(mapping, "pick");
        return .{
            .x = self.bounds.x + scalar(value, "x") * self.bounds.w / self.width,
            .y = self.bounds.y + scalar(value, "y") * self.bounds.h / self.height,
            .w = scalar(value, "w") * self.bounds.w / self.width,
            .h = scalar(value, "h") * self.bounds.h / self.height,
            .mapping = if (pick) .pick else if (j.eq(mapping, "log")) .log else .linear,
            .a = if (pick) null else scalar(value, "a"),
            .b = if (pick) null else scalar(value, "b"),
        };
    }
};

test "the viewport and pointer are inverse even when drawing a resized image" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const image = Image.init(.{ .x = 83.5, .y = 117, .w = 489, .h = 320 }, 1680, 800);
    const p = image.window(try j.obj(arena.allocator(), .{
        .x = j.V{ .float = 100.5 },
        .y = j.int(36),
        .w = j.int(1500),
        .h = j.int(640),
        .mapping = j.string("log"),
        .a = j.int(2000),
        .b = j.int(20),
    }));
    try std.testing.expectApproxEqAbs(850.5, image.sourceX(p.x + p.w / 2), 1e-10);
    try std.testing.expectApproxEqAbs(356, image.sourceY(p.y + p.h / 2), 1e-10);
    try std.testing.expect(p.mapping == .log and p.a == 2000 and p.b == 20);
}
