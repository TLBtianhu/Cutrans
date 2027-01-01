const std = @import("std");
const ct = @import("cutrans");
const side = 512;

// A square wavefront table covers every signed displacement in the field.
// Each pass drags a different window over it and adds into the mutable field.
const Workspace = struct {
    wave: [2 * side][2 * side]i8,
    field: [side][side]i32,

    fn init(allocator: std.mem.Allocator, pitch: u8) ?*Workspace {
        const ws = allocator.create(Workspace) catch return null;
        for (&ws.wave, 0..) |*row, j| {
            const y = @as(i32, @intCast(j)) - side;
            for (row, 0..) |*sample, i| {
                const x = @as(i32, @intCast(i)) - side;
                const distance: u32 = @intFromFloat(@sqrt(@as(f64, @floatFromInt(x * x + y * y)) * 16));
                const phase = (distance % (4 * @as(u32, pitch))) * 256 / (4 * @as(u32, pitch));
                sample.* = @intCast(@as(i32, @intCast(@min(phase, 256 - phase))) - 64);
            }
        }
        return ws;
    }

    fn draw(ws: *Workspace, c: ct.Call, seed: u32) ct.Value {
        for (&ws.field) |*row| @memset(row, 0);
        const q = c.request();
        const count: usize = @intFromFloat(c.number(q, "sources"));
        const phase: u32 = @intFromFloat(c.number(q, "phase"));
        var state = seed +% 65537 *% phase;
        for (0..count) |_| {
            if (c.cancelled()) return null;
            state = state *% 1664525 +% 1013904223;
            const x = state >> 23;
            const y = (state >> 14) & (side - 1);
            for (&ws.field, 0..) |*row, j| {
                const band = ws.wave[j + side - y][side - x ..][0..side];
                for (row, band) |*sum, v| sum.* += v;
            }
        }
        const width: usize = @intFromFloat(c.number(q, "width"));
        const height: usize = @intFromFloat(c.number(q, "height"));
        const out = c.buffer(width * height * 4) orelse return null;
        for (0..height) |y| {
            const row = &ws.field[y * side / height];
            for (0..width) |x| {
                const v: u8 = @intCast(std.math.clamp(128 + @divFloor(row[x * side / width], 2), 0, 255));
                out.bytes[4 * (y * width + x) ..][0..4].* = .{ v -| 95, v, 250 -| v / 2, 255 };
            }
        }
        return out.value;
    }
};

const Params = struct { pitch: u8, inject_failure: bool };

fn create(arg: ?*anyopaque, memory: *ct.Memory) callconv(.c) ?*anyopaque {
    const params: *const Params = @ptrCast(@alignCast(arg.?));
    const ws = Workspace.init(memory.allocator(), params.pitch) orelse return null;
    if (params.inject_failure) {
        memory.allocator().destroy(ws);
        return null;
    }
    return ws;
}

fn destroy(obj: ?*anyopaque, memory: *ct.Memory) callconv(.c) void {
    const ws: *Workspace = @ptrCast(@alignCast(obj.?));
    memory.allocator().destroy(ws);
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    var params = Params{
        .pitch = @intFromFloat(c.number(values, "pitch")),
        .inject_failure = c.matches(c.request(), "probe", "fail"),
    };
    const seed: u32 = @intFromFloat(c.number(values, "seed"));
    if (!c.matches(c.request(), "probe", "private")) {
        var status: ct.InstanceStatus = .unavailable;
        if (c.acquire(.{
            .status = &status,
            .kind = "wavefield/1",
            .key = &.{params.pitch},
            .mode = .exclusive,
            .hint_bytes = @sizeOf(Workspace),
        }, &params, create, destroy)) |lease| {
            defer lease.release();
            const ws: *Workspace = @ptrCast(@alignCast(lease.object));
            return ws.draw(c, seed);
        }
        if (status == .cancelled or c.cancelled()) return null;
        if (status == .failed) return c.fail("涟漪工作区构造失败");
        if (status != .budget) return c.fail("无法借用涟漪工作区");
    }
    const allocator = c.allocator();
    const ws = Workspace.init(allocator, params.pitch) orelse return c.fail("无法分配涟漪工作区");
    defer allocator.destroy(ws);
    return ws.draw(c, seed);
}
