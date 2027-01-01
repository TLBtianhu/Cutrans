const ct = @import("cutrans");
extern fn glass_curve(input: u8) u8;
extern "c" fn usleep(microseconds: u32) c_int;

const Atlas = struct {
    data: []u8,

    pub fn init(memory: *ct.Memory, args: Style) !Atlas {
        const data = try memory.allocator().alloc(u8, 256 * 256 * 4);
        for (0..256) |v| {
            const sky = @as(usize, glass_curve(@intCast(v)));
            for (0..256) |u| {
                const sun = @as(usize, glass_curve(@intCast(u)));
                const i = (v * 256 + u) * 4;
                const warm: u8 = @intCast(18 + (sun * 210 + sky * 22) / 255);
                const cold: u8 = @intCast(53 + ((255 - sun) * 104 + sky * 90) / 255);
                data[i..][0..4].* = .{
                    if (args.mirror) cold else warm,
                    @intCast(13 + (sky * (216 - args.tone / 4) + sun * 21) / 255),
                    if (args.mirror) warm else cold,
                    255,
                };
            }
        }
        return .{ .data = data };
    }

    pub fn deinit(a: *Atlas, memory: *ct.Memory) void {
        memory.allocator().free(a.data);
    }
};

const Style = struct { tone: u8, mirror: bool };

pub fn open(raw: *ct.CT, tone: u8, ticket: *?*anyopaque, comptime mirror: bool) ?[*]const u8 {
    const c = ct.Call{ .raw = raw };
    const style = Style{ .tone = tone, .mirror = mirror };
    const key = [_]u8{tone};
    ticket.* = null;
    var status: ct.InstanceStatus = .unavailable;
    const data = if (ct.Pool(Atlas, Style).borrow(c, .{
        .status = &status,
        .kind = "rgba-sheet/1",
        .key = &key,
        .mode = .shared,
    }, style)) |sheet| blk: {
        ticket.* = sheet.lease.token;
        break :blk sheet.item.data;
    } else blk: {
        if (status != .budget or c.cancelled()) return null;
        const temporary = Atlas.init(c.memory(), style) catch return null;
        break :blk temporary.data;
    };

    // Explicit test window, zero in normal renders. No delay in init/drop.
    var left: usize = @intFromFloat(c.number(c.request(), "holdMs"));
    while (left != 0 and !c.cancelled()) {
        const step: usize = @min(left, 20);
        _ = usleep(@intCast(step * 1000));
        left -= step;
    }
    return data.ptr;
}

pub fn close(raw: *ct.CT, data: [*]const u8, ticket: ?*anyopaque) void {
    if (ticket) |lease| {
        raw.releaseInstance.?(raw, lease);
    } else {
        const c = ct.Call{ .raw = raw };
        c.allocator().free(@constCast(data[0 .. 256 * 256 * 4]));
    }
}
