const ct = @import("cutrans");
const lookup = @import("table").lookup;
const ReadCard = *const fn (*ct.CT, u32) callconv(.c) i32;

// On the loom, bit zero controls shaft zero.
fn shaftBits(card: u8) u8 {
    return @bitReverse(card);
}

export fn loom_mask(raw: *ct.CT, pick: u32) i32 {
    const c = ct.Call{ .raw = raw };
    const draft = c.bind("loom.draft", "loom_card") orelse return -1;
    const card = draft.invoke(ReadCard, .{pick});
    if (card < 0 or card > 255) return -1;
    return lookup(c, "shaft-bits/1", 256, shaftBits, @intCast(card)) orelse return -1;
}
