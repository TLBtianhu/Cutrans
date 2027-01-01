const ct = @import("cutrans");

// 前四纬从 7 号综递减取奇数，后四纬从 6 号综递减取偶数。
fn lift(pick: u32) u8 {
    return @intCast(7 - pick / 4 - 2 * (pick % 4));
}

const Plan = struct {
    lifts: [8]u8,

    pub fn init(_: *ct.Memory, _: void) error{}!Plan {
        var result: Plan = undefined;
        for (&result.lifts, 0..) |*entry, i| entry.* = lift(@intCast(i));
        return result;
    }
};

export fn loom_lift(raw: *ct.CT, pick: u32) i32 {
    if (pick >= 8) return -1;
    const call = ct.Call{ .raw = raw };
    var status: ct.InstanceStatus = undefined;
    const plan = ct.Pool(Plan, void).borrow(call, .{
        .kind = "reverse-lifts/1",
        .key = "",
        .status = &status,
    }, {}) orelse {
        if (call.cancelled() or status != .budget) return -1;
        return lift(pick);
    };
    defer plan.release();
    if (call.cancelled()) return -1;
    return plan.item.lifts[pick];
}
