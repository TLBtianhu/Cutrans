//! Latency and value ranges of every processor. Names, titles and layout live
//! in the manifest of the effect that uses it.
const std = @import("std");
const table = @import("table.zig");
pub const limit = table.limit;
pub const Values = table.Values;
pub const Id = table.Id;
pub const beats = table.beats;
pub const Spec = struct {
    id: Id,
    controls: []const table.Control,
    aux: bool = false,
    pub fn defaults(s: Spec) Values {
        var v: Values = @splat(0);
        for (s.controls, 0..) |c, i| v[i] = c.initial;
        return v;
    }
    pub fn find(s: Spec, key: []const u8) ?usize {
        for (s.controls, 0..) |c, i| if (std.mem.eql(u8, c.key, key)) return i;
        return null;
    }
    pub fn oversampling(s: Spec) usize {
        return switch (s.id) {
            .drive, .clip, .harmonics => @import("oversample.zig").factor,
            else => 1,
        };
    }
    pub fn samples(s: Spec, rate: f64) usize {
        return switch (s.id) {
            .drive, .clip, .harmonics => @import("oversample.zig").latency,
            .limiter => @max(48, @as(usize, @intFromFloat(@round(rate * 0.003)))),
            .cleanup => 1024,
            .carve, .silk, .near => @import("mask.zig").n,
            .formant => @import("formant.zig").latency(rate),
            .@"align" => @import("align.zig").latency(rate),
            .impulse => @import("impulse.zig").latency,
            .plosive => @import("repair.zig").Plosive.latency(rate),
            .prism => @import("repair.zig").Prism.latency(rate),
            .pitch => @intFromFloat(@round(rate * 0.035)),
            else => 0,
        };
    }
};
pub const catalog = block: {
    @setEvalBranchQuota(20000);
    var rows: [table.catalog.len]Spec = undefined;
    for (&rows, table.catalog) |*dst, row| dst.* = .{ .id = row.id, .controls = row.controls, .aux = row.aux };
    break :block rows;
};
pub fn spec(id: Id) *const Spec {
    return &catalog[@backingInt(id)];
}
