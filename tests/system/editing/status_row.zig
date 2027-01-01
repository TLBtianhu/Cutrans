//! Geometry only. No drawing context or font library is used by reserve.
const std = @import("std");
const Row = @import("graphics").StatusRow;
const expect = std.testing.expect;
const equal = std.testing.expectEqual;

const initial = Row{ .ctx = undefined, .left = 4.5, .right = 104.5, .baseline = 12, .unit = 1.5, .gap = 5 };

test "reserve respects priority, side and scaled gap, then shrinks to remaining width" {
    var row = initial;
    try equal(Row.Space{ .x = 74.5, .width = 30 }, row.reserve(.right, 18, 30).?);
    try equal(62.5, row.available());
    try equal(Row.Space{ .x = 4.5, .width = 62.5 }, row.reserve(.left, 40, 80).?);
    try equal(0, row.available());
    try expect(row.reserve(.left, 0, 1) == null);
}

test "folded and invalid controls leave both edges intact, including zero width" {
    var row = initial;
    try expect(row.reserve(.left, 0, 0) == null);
    try expect(row.reserve(.right, -1, 5) == null);
    try expect(row.reserve(.left, 20, 19) == null);
    try expect(row.reserve(.right, 100.01, 120) == null);
    try equal(initial.left, row.left);
    try equal(initial.right, row.right);
    try equal(Row.Space{ .x = 4.5, .width = 100 }, row.reserve(.right, 100, 120).?);
}
