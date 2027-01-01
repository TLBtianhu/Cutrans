// Public client of lab.table, compiled by both consumers.
const ct = @import("cutrans");
const std = @import("std");
extern fn grid_create(arg: ?*anyopaque, memory: *ct.Memory) ?*anyopaque;
extern fn grid_drop(ptr: ?*anyopaque, memory: *ct.Memory) void;
extern fn grid_sum(ptr: ?*const anyopaque, phase: u32, x: u32, y: u32, w: u32, h: u32) u32;

pub const Reader = struct {
    lease: ?ct.Lease,
    phase: u8,

    pub fn sum(r: Reader, x: u32, y: u32, w: u32, h: u32) u32 {
        return grid_sum(if (r.lease) |l| l.object else null, r.phase, x, y, w, h);
    }
};

pub fn render(raw: *ct.CT, values: ct.Value, comptime sample: fn (Reader, u32, u32) i32) ct.Value {
    const c = ct.Call{ .raw = raw };
    // Read phase for each call, including hits. Pan changes which rectangles
    // to read, never the full source image or its integral table.
    var phase: u8 = @intFromFloat(c.number(values, "phase"));
    const x: u32 = @intFromFloat(c.number(c.request(), "x"));
    const y: u32 = @intFromFloat(c.number(c.request(), "y"));
    const table = c.linked("lab.table") orelse return null;
    var status: ct.InstanceStatus = .unavailable;
    const lease = table.acquire(.{
        .status = &status,
        .kind = "rings/3072/u32/1",
        .key = std.mem.asBytes(&phase),
        .mode = .shared,
    }, &phase, grid_create, grid_drop);
    defer if (lease) |held| held.release();
    if (status == .cancelled or c.cancelled()) return null;
    if (lease == null and status != .budget) return c.fail("无法借用积分表");
    const reader = Reader{ .phase = phase, .lease = lease };
    // A diagnostic request cross-checks every pixel while the lease is live.
    // It gives the test two overlapping readers without a timing delay in the plugin.
    if (lease != null and c.matches(c.request(), "probe", "verify")) {
        const direct = Reader{ .phase = phase, .lease = null };
        for (0..3072) |j| {
            if (c.cancelled()) return null;
            for (0..3072) |i| {
                const a = reader.sum(@intCast(i), @intCast(j), 1, 1);
                const b = direct.sum(@intCast(i), @intCast(j), 1, 1);
                if (a != b) return c.fail("积分表和直接计算得到的亮度不同");
            }
        }
    }
    const result = c.object() orelse return null;
    const cells = c.array() orelse return null;
    for (0..16) |j| {
        if (c.cancelled()) return null;
        for (0..32) |i| {
            const n = sample(reader, x + @as(u32, @intCast(i * 8)), y + @as(u32, @intCast(j * 8)));
            c.append(cells, c.num(@floatFromInt(n)) orelse return null);
        }
    }
    c.put(result, "cells", cells);
    return result;
}

// Turn the measured grid into a heat map. A player reads only the projection.
pub fn paint(raw: *ct.CT, projection: ct.Value, comptime bipolar: bool) ct.Value {
    const c = ct.Call{ .raw = raw };
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const cells = c.get(projection, "cells");
    if (c.count(cells) != 512) return c.fail("需要 32 × 16 格的测量结果");
    var colors: [512][4]u8 = undefined;
    for (&colors, 0..) |*color, i| {
        const v = c.scalar(c.at(cells, i)) / (if (bipolar) 8160.0 else 16320.0);
        const ink: [3]u8 = if (v < 0) .{ 255, 130, 64 } else .{ 64, 221, 203 };
        const dark = [3]u8{ 13, 22, 43 };
        for (0..3) |k| color[k] = dark[k] + @as(u8, @intFromFloat(@as(f64, @floatFromInt(ink[k] - dark[k])) * @min(1.0, @abs(v))));
        color[3] = 255;
    }
    const out = c.buffer(w * h * 4) orelse return null;
    for (0..h) |y| {
        for (0..w) |x| out.bytes[(y * w + x) * 4 ..][0..4].* = colors[(y * 16 / h) * 32 + x * 32 / w];
    }
    return out.value;
}
