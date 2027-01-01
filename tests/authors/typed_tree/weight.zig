const ct = @import("cutrans");
const std = @import("std");

const File = opaque {};
extern "c" fn fopen(path: ct.String, mode: ct.String) ?*File;
extern "c" fn fgetc(stream: *File) c_int;
extern "c" fn ferror(stream: *File) c_int;
extern "c" fn fclose(stream: *File) c_int;

const Weight = struct {
    value: u32,

    pub fn init(_: *ct.Memory, path: ct.String) !Weight {
        const file = fopen(path, "rb") orelse return error.MissingWeight;
        defer _ = fclose(file);
        const byte = fgetc(file);
        if (byte < '1' or byte > '9' or fgetc(file) != -1 or ferror(file) != 0) return error.InvalidWeight;
        return .{ .value = @intCast(byte - '0') };
    }
};

// 三层故意使用同名附件、相同种类与依赖当前包摘要的键。
pub fn read(c: ct.Call, out: ct.Value, field: ct.String, digest_field: ct.String) ?u32 {
    if (c.cancelled()) return null;
    const digest = c.fileDigest(null, "weight") orelse return null;
    const path = c.file(null, "weight") orelse return null;
    const key = std.mem.span(digest);
    if (key.len != 64) return null;
    const lease = ct.Pool(Weight, ct.String).borrow(c, .{
        .kind = "weight/1",
        .key = key[0..64].* ++ "/weight",
    }, path) orelse return null;
    defer lease.release();
    const value = lease.item.value;
    if (!c.putNumber(out, field, @floatFromInt(value))) return null;
    if (!c.putText(out, digest_field, digest)) return null;
    return value;
}
