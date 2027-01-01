const ct = @import("cutrans");

const Table = struct {
    values: [256]u32,

    pub fn init(_: *ct.Memory, _: void) !Table {
        var table: Table = undefined;
        for (&table.values, 0..) |*entry, i| entry.* = @intCast(i * i);
        return table;
    }
};

export fn square(raw: *ct.CT, index: u8) ct.Value {
    const c = ct.Call{ .raw = raw };
    var status: ct.InstanceStatus = .unavailable;
    const lease = ct.Pool(Table, void).borrow(c, .{
        .kind = "squares", .key = "", .status = &status, .hint_bytes = @sizeOf(Table),
    }, {}) orelse {
        if (status != .budget) return c.fail("table unavailable");
        return c.num(@floatFromInt(@as(u32, index) * index));
    };
    defer lease.release();
    return c.num(@floatFromInt(lease.item.values[index]));
}
