//! Times as people type them, next to the clock that shows them.
const std = @import("std");

/// Reads seconds, or minutes and hours the way the clock writes them.
pub fn parse(given: []const u8) ?f64 {
    var text = std.mem.trim(u8, given, " s");
    const minus = std.mem.startsWith(u8, text, "-") or std.mem.startsWith(u8, text, "−");
    if (minus) text = text[if (text[0] == '-') 1 else "−".len..];
    var total: f64 = 0;
    var parts = std.mem.splitScalar(u8, text, ':');
    while (parts.next()) |part| {
        const x = std.fmt.parseFloat(f64, part) catch return null;
        if (!std.math.isFinite(x) or x < 0) return null;
        total = total * 60 + x;
    }
    return if (total > 1e9) null else if (minus) -total else total;
}

test "typed times read back what the clock shows" {
    const cases = .{ .{ "3.5", 3.5 }, .{ "1:05", 65 }, .{ "−1:05.250", -65.25 }, .{ "-2 s", -2 }, .{ "1:00:00", 3600 } };
    inline for (cases) |x| try std.testing.expectEqual(@as(?f64, x[1]), parse(x[0]));
    for ([_][]const u8{ "", "abc", "1:", "1:-5", "nan", "9e99" }) |bad| try std.testing.expectEqual(@as(?f64, null), parse(bad));
}
