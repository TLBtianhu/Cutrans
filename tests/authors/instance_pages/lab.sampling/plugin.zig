const std = @import("std");
const ct = @import("cutrans");
const api = @import("luma");

comptime {
    api.Luma.implement(&rowSum);
}

const Samples = [1024]u32;

fn pixel(x: usize, y: u32) u32 {
    return ((@as(u32, @intCast(x)) + 9) * (y + 17)) % 251 + 1;
}

const Row = struct {
    samples: ?*Samples,
    y: u32,

    pub fn init(memory: *ct.Memory, y: u32) !Row {
        const samples = try memory.allocator().create(Samples);
        for (samples, 0..) |*v, x| v.* = pixel(x, y);
        memory.reportPool(memory, @sizeOf(Row), @sizeOf(Samples), @sizeOf(Samples), 0);
        return .{ .samples = samples, .y = y };
    }

    pub fn shrink(self: *Row, memory: *ct.Memory) void {
        self.deinit(memory);
        memory.reportPool(memory, @sizeOf(Row), 0, 0, 0);
    }

    pub fn deinit(self: *Row, memory: *ct.Memory) void {
        if (self.samples) |samples| memory.allocator().destroy(samples);
        self.samples = null;
    }

    // 收缩后在栈上逐点计算，共享读取者无需原地写回。
    fn sum(self: Row) u32 {
        var total: u32 = 0;
        for (0..1024) |x| total += if (self.samples) |s| s[x] else pixel(x, self.y);
        return total;
    }
};

fn rowSum(raw: *ct.CT, y: u32) callconv(.c) u32 {
    const c = ct.Call{ .raw = raw };
    if (y > 1023 or c.cancelled()) return 0;
    var status: ct.InstanceStatus = undefined;
    const row = ct.Pool(Row, u32).borrow(c, .{
        .kind = "luma/1",
        .key = std.mem.asBytes(&y),
        .status = &status,
    }, y) orelse {
        if (c.cancelled() or status != .budget) return 0;
        return (Row{ .samples = null, .y = y }).sum();
    };
    defer row.release();
    return row.item.sum();
}
