//! Compare the original output while its byte leaves are still borrowed.
//! Pool tokens, file encoders, frame IDs and plugin statistics never enter it.
const std = @import("std");
const j = @import("../values.zig");
const Pool = @import("../execution/bridge_pool.zig").Pool;
const Hash = std.crypto.hash.sha2.Sha256;

fn word(h: *Hash, bits: u64) void {
    var data: [8]u8 = undefined;
    std.mem.writeInt(u64, &data, bits, .little);
    h.update(&data);
}

fn bytes(h: *Hash, data: j.S) void {
    word(h, data.len);
    h.update(data);
}

fn less(_: void, x: j.S, y: j.S) bool {
    return std.mem.lessThan(u8, x, y);
}

fn append(a: j.A, pool: *const Pool, h: *Hash, value: j.V) !void {
    switch (value) {
        .null => h.update("n"),
        .bool => |v| h.update(if (v) "t" else "f"),
        .integer => |v| {
            h.update("i");
            word(h, @bitCast(v));
        },
        .float => |v| {
            h.update("d");
            word(h, @bitCast(v));
        },
        .string => |v| {
            h.update("s");
            bytes(h, v);
        },
        .number_string => {
            // A resource name and cost say nothing about its content.
            h.update("b");
            bytes(h, pool.data(value) orelse return error.UncomparableProjection);
        },
        .array => |array| {
            h.update("a");
            word(h, array.items.len);
            for (array.items) |item| try append(a, pool, h, item);
        },
        .object => |object| {
            h.update("o");
            word(h, object.count());
            const keys = try a.dupe(j.S, object.keys());
            defer a.free(keys);
            std.mem.sort(j.S, keys, {}, less);
            for (keys) |key| {
                bytes(h, key);
                try append(a, pool, h, object.get(key).?);
            }
        },
    }
}

pub fn digest(a: j.A, pool: *const Pool, value: j.V) !j.S {
    var h = Hash.init(.{});
    try append(a, pool, &h, value);
    return a.dupe(u8, &std.fmt.bytesToHex(h.finalResult(), .lower));
}

test "output comparison sorts keys but preserves types, lengths and order" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const original = try digest(a, &.{}, try std.json.parseFromSliceLeaky(j.V, a,
        \\{"b":["ab","c"],"a":1}
    , .{}));
    for ([_]j.S{
        \\{"a":1,"b":["ab","c"]}
        ,
        \\{"a":1,"b":["a","bc"]}
        ,
        \\{"a":1,"b":["c","ab"]}
        ,
        \\{"a":"1","b":["ab","c"]}
        ,
    }, 0..) |json, index| {
        const value = try std.json.parseFromSliceLeaky(j.V, a, json, .{});
        try std.testing.expect(j.eq(original, try digest(a, &.{}, value)) == (index == 0));
    }
    try std.testing.expectError(error.UncomparableProjection, digest(a, &.{}, .{ .number_string = "null" }));
}
