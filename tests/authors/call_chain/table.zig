// Each caller compiles its own fixed conversion table into its package.
// Only the package owning the active Call can borrow that table.
const ct = @import("cutrans");

pub fn lookup(c: ct.Call, comptime kind: ct.String, comptime count: usize, comptime convert: fn (u8) u8, index: u8) ?u8 {
    if (index >= count or c.cancelled()) return null;
    const Table = struct {
        entries: [count]u8,

        pub fn init(_: *ct.Memory, _: void) !@This() {
            var table: @This() = undefined;
            for (&table.entries, 0..) |*entry, i| entry.* = convert(@intCast(i));
            return table;
        }
    };
    var status: ct.InstanceStatus = undefined;
    const lease = ct.Pool(Table, void).borrow(c, .{
        .kind = kind,
        .key = "",
        .status = &status,
    }, {}) orelse {
        if (c.cancelled() or status != .budget) return null;
        return convert(index);
    };
    defer lease.release();
    return lease.item.entries[index];
}
