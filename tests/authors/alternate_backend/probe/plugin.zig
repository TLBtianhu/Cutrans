const ct = @import("cutrans");

extern fn loom_lift(raw: *ct.CT, pick: u32) i32;

export fn ct_service(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const lifts = c.linked("loom.lifts") orelse return c.fail("missing loom.lifts");
    const result = c.array() orelse return null;
    for ([_]u32{ 0, 1, 2, 3, 4, 5, 6, 7, 8, 0xffffffff }) |pick| {
        const value = loom_lift(lifts.raw, pick);
        c.append(result, c.num(@floatFromInt(value)));
    }
    return result;
}
