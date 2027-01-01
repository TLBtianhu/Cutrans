const ct = @import("cutrans");

fn lit(number: usize) u32 {
    const segments = [_]u32{ 6, 2, 5, 5, 4, 5, 6, 3, 7, 6 };
    var n = number;
    var count: u32 = 0;
    while (true) {
        count += segments[n % 10];
        n /= 10;
        if (n == 0) return count;
    }
}

// Sum of lit segments for all numbers in [0, i), without leading zeros.
const Prefix = struct {
    mem: *ct.Memory,
    sums: ?[]u32 = null,

    pub fn init(m: *ct.Memory, _: void) !Prefix {
        return .{ .mem = m };
    }

    fn table(self: *Prefix, c: ct.Call) ?[]const u32 {
        if (self.sums) |s| return s;
        const a = self.mem.allocator();
        const s = a.alloc(u32, 65536) catch return null;
        s[0] = 0;
        for (1..s.len) |i| {
            if (i % 1024 == 0 and c.cancelled()) {
                a.free(s);
                return null;
            }
            s[i] = s[i - 1] + lit(i - 1);
        }
        self.sums = s;
        return s;
    }

    pub fn shrink(self: *Prefix, m: *ct.Memory) void {
        if (self.sums) |s| m.allocator().free(s);
        self.sums = null;
    }

    pub fn deinit(self: *Prefix, m: *ct.Memory) void {
        self.shrink(m);
    }
};

fn countLit(c: ct.Call, first: usize, end: usize) ?u32 {
    if (ct.Pool(Prefix, void).borrow(c, .{
        .kind = "decimal-segment-prefix/1",
        .key = "",
        .mode = .exclusive,
    }, {})) |handle| {
        defer handle.release();
        if (handle.item.table(c)) |s| return s[end] - s[first];
    }
    if (c.cancelled()) return null;
    var sum: u32 = 0;
    for (first..end) |n| {
        if (n % 1024 == 0 and c.cancelled()) return null;
        sum += lit(n);
    }
    return sum;
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const first: usize = @intFromFloat(c.number(values, "first"));
    const last: usize = @intFromFloat(c.number(c.request(), "last"));
    if (first > last) return c.fail("结束编号小于起始编号");
    const sum = countLit(c, first, last + 1) orelse return null;
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "lit", @floatFromInt(sum))) return null;
    return out;
}
