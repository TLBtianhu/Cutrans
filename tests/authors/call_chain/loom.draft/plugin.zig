const ct = @import("cutrans");
const lookup = @import("table").lookup;
extern fn loom_lift(raw: *ct.CT, pick: u32) i32;

// The first shaft is punched at the left edge of the card.
fn punch(lift: u8) u8 {
    return @as(u8, 0x80) >> @intCast(lift);
}

export fn loom_card(raw: *ct.CT, pick: u32) i32 {
    const c = ct.Call{ .raw = raw };
    const pattern = c.linked("loom.lifts") orelse return -1;
    const lift = loom_lift(pattern.raw, pick);
    if (lift < 0 or lift > 7) return -1;
    return lookup(c, "punch/1", 8, punch, @intCast(lift)) orelse return -1;
}
