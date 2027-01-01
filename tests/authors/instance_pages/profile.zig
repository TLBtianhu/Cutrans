const ct = @import("cutrans");

const Profile = struct {
    rows: [257]u32,

    pub fn init(_: *ct.Memory, _: void) !Profile {
        return .{ .rows = undefined };
    }
};

pub fn measure(c: ct.Call, values: ct.Value, source: anytype, comptime weighted: bool) ct.Value {
    const first: u32 = @intFromFloat(c.number(values, "first"));
    var status: ct.InstanceStatus = undefined;
    const workspace = ct.Pool(Profile, void).borrow(c, .{
        .kind = "profile/1",
        .key = "",
        .mode = .exclusive,
        .status = &status,
    }, {});
    defer if (workspace) |pool| pool.release();
    if (c.cancelled()) return null;
    if (workspace == null and status != .budget) return c.fail("无法取得行亮度工作区");
    var temporary: Profile = undefined;
    const profile = if (workspace) |pool| pool.item else &temporary;
    for (&profile.rows, 0..) |*row, i| {
        row.* = source.invoke(.{first + @as(u32, @intCast(i))});
        if (row.* == 0) return if (c.cancelled()) null else c.fail("读取亮度行失败");
    }
    var total: u64 = 0;
    for (profile.rows, 1..) |row, i| total += if (weighted) i * row else row;
    const out = c.object() orelse return null;
    return if (c.putNumber(out, if (weighted) "moment" else "energy", @floatFromInt(total))) out else null;
}
