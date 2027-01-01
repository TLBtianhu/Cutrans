const ct = @import("cutrans");
const std = @import("std");

extern fn fopen(path: ct.String, mode: ct.String) ?*anyopaque;
extern fn fread(ptr: [*]u8, size: usize, count: usize, stream: *anyopaque) usize;
extern fn fclose(stream: *anyopaque) c_int;
extern fn ferror(stream: *anyopaque) c_int;

const Source = struct { path: ct.String };

const Pattern = struct {
    order: [8]u8,

    fn load(path: ct.String) !Pattern {
        const file = fopen(path, "rb") orelse return error.MissingOrder;
        defer _ = fclose(file);
        var bytes: [10]u8 = undefined;
        if (fread(&bytes, 1, bytes.len, file) != 9 or ferror(file) != 0 or bytes[8] != '\n')
            return error.BadLength;
        var pattern: Pattern = undefined;
        var used: u8 = 0;
        for (bytes[0..8], &pattern.order) |digit, *lift| {
            if (digit < '0' or digit > '7') return error.BadLift;
            lift.* = digit - '0';
            used |= @as(u8, 1) << @intCast(lift.*);
        }
        if (used != 255) return error.RepeatedLift;
        return pattern;
    }

    pub fn init(_: *ct.Memory, source: Source) !Pattern {
        return load(source.path);
    }
};

export fn loom_lift(raw: *ct.CT, pick: u32) i32 {
    const c = ct.Call{ .raw = raw };
    if (pick >= 8 or c.cancelled()) return -1;
    const name = "order.txt";
    const digest = c.fileDigest(null, name) orelse return -1;
    const path = c.file(null, name) orelse return -1;
    var key: [64 + name.len]u8 = undefined;
    @memcpy(key[0..64], std.mem.span(digest));
    @memcpy(key[64..], name);
    var status: ct.InstanceStatus = undefined;
    const lease = ct.Pool(Pattern, Source).borrow(c, .{
        .kind = "lift-order/1",
        .key = &key,
        .status = &status,
    }, .{ .path = path }) orelse {
        if (c.cancelled() or status != .budget) return -1;
        const pattern = Pattern.load(path) catch return -1;
        return pattern.order[pick];
    };
    defer lease.release();
    return lease.item.order[pick];
}
