//! Colour tables in the .cube text format, as exported by grading programs.
const std = @import("std");
const image = @import("image.zig");
const P = image.P;

pub const Table = struct {
    size: usize,
    cells: []const [3]f32,

    pub fn look(t: Table, rgb: P) P {
        const top = image.f(t.size - 1);
        const v = @min(@max(rgb, image.all(0)), image.all(1)) * image.all(top);
        const base = @min(@floor(v), image.all(@max(0, top - 1)));
        const part = v - base;
        const i: @Vector(4, u32) = @intFromFloat(base);
        var out = image.all(0);
        for (0..8) |k| {
            const r = i[0] + (k & 1);
            const g = i[1] + (k >> 1 & 1);
            const b = i[2] + (k >> 2);
            const w = (if (k & 1 == 1) part[0] else 1 - part[0]) * (if (k >> 1 & 1 == 1) part[1] else 1 - part[1]) * (if (k >> 2 == 1) part[2] else 1 - part[2]);
            const c = t.cells[r + t.size * (g + t.size * b)];
            out += P{ c[0], c[1], c[2], 0 } * image.all(w);
        }
        return out;
    }
};
/// Plain numbers. The general parser needs quad precision, which a package
/// cannot bring along.
pub fn number(text: []const u8) ?f32 {
    var x: f64 = 0;
    var scale: f64 = 0;
    var i: usize = 0;
    var digits: usize = 0;
    const minus = text.len > 0 and text[0] == '-';
    if (text.len > 0 and (text[0] == '-' or text[0] == '+')) i = 1;
    while (i < text.len) : (i += 1) switch (text[i]) {
        '0'...'9' => {
            x = x * 10 + @as(f64, @floatFromInt(text[i] - '0'));
            scale *= 10;
            digits += 1;
        },
        '.' => if (scale != 0) return null else {
            scale = 1;
        },
        'e', 'E' => {
            const power = std.fmt.parseInt(i8, text[i + 1 ..], 10) catch return null;
            x *= std.math.pow(f64, 10, @floatFromInt(power));
            break;
        },
        else => return null,
    };
    if (digits == 0) return null;
    if (scale > 1) x /= scale;
    return @floatCast(if (minus) -x else x);
}
pub fn sizeOf(text: []const u8) ?usize {
    var lines = std.mem.tokenizeAny(u8, text, "\r\n");
    while (lines.next()) |line| {
        if (!std.mem.startsWith(u8, line, "LUT_3D_SIZE")) continue;
        const n = std.fmt.parseInt(usize, std.mem.trim(u8, line["LUT_3D_SIZE".len..], " \t"), 10) catch return null;
        return if (n >= 2 and n <= 129) n else null;
    }
    return null;
}
/// Fill `cells`, size cubed of them. False when the table is incomplete.
pub fn read(text: []const u8, cells: [][3]f32) bool {
    var lines = std.mem.tokenizeAny(u8, text, "\r\n");
    var n: usize = 0;
    while (lines.next()) |line| {
        var words = std.mem.tokenizeAny(u8, line, " \t");
        const first = number(words.next() orelse continue) orelse continue;
        const second = number(words.next() orelse continue) orelse continue;
        const third = number(words.next() orelse continue) orelse continue;
        if (n == cells.len) return false;
        cells[n] = .{ first, second, third };
        n += 1;
    }
    return n == cells.len;
}
test "read and look up" {
    const text = "TITLE \"x\"\nLUT_3D_SIZE 2\nDOMAIN_MIN 0 0 0\n0 0 0\n1 0 0\n0 1 0\n1 1 0\n0 0 .5\n1.0 0 5e-1\n0 1 .5\n1 1 .5\n";
    try std.testing.expectEqual(@as(?usize, 2), sizeOf(text));
    var cells: [8][3]f32 = undefined;
    // The domain rows start with a word, so they never look like colours.
    try std.testing.expect(read(text, &cells));
    const t = Table{ .size = 2, .cells = &cells };
    const v = t.look(.{ 0.25, 0.5, 1, 1 });
    try std.testing.expectApproxEqAbs(@as(f32, 0.25), v[0], 1e-6);
    try std.testing.expectApproxEqAbs(@as(f32, 0.5), v[2], 1e-6);
    try std.testing.expectEqual(@as(?f32, -0.012), number("-1.2e-2"));
}
