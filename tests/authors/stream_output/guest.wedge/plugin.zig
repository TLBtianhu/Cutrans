const ct = @import("cutrans");
const std = @import("std");

const width = 16384;
const rows = 64;
const size = width * rows;
const blank = "P5\n16384 00000\n255\n";

fn header(strips: usize) [blank.len]u8 {
    var bytes = blank.*;
    var digits = rows * strips;
    for (0..5) |i| {
        bytes[13 - i] = '0' + @as(u8, @intCast(digits % 10));
        digits /= 10;
    }
    return bytes;
}

fn pattern(bytes: []u8, phase: usize, copy: usize, strip: usize) void {
    for (0..rows) |y| {
        const base = phase + copy * 23 + strip * 7 + y;
        // The first eight columns also identify the absolute strip number.
        const row = bytes[y * width ..][0..width];
        @memset(row, @truncate(base));
        std.mem.writeInt(u64, row[0..8], @intCast(strip), .little);
    }
}

fn proof(c: ct.Call, values: ct.Value, phase: usize) ct.Value {
    const image = c.buffer(blank.len + size) orelse return null;
    @memcpy(image.bytes[0..blank.len], &header(1));
    pattern(image.bytes[blank.len..], phase, 0, 0);
    const id = c.store("wedge-00.pgm", image.value);
    if (id == 0) return null;
    const updated = c.clone(values) orelse return null;
    if (!c.putNumber(updated, "proof", @floatFromInt(id))) return null;
    return updated;
}

export fn ct_render(_: *ct.CT, values: ct.Value) ct.Value {
    return values;
}

export fn ct_action(raw: *ct.CT, _: ct.String, values: ct.Value, args: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const phase: usize = @intFromFloat(c.number(values, "phase"));
    if (!c.exporting()) return proof(c, values, phase);
    const strips: usize = @intFromFloat(c.number(args, "strips"));
    const copies: usize = @intFromFloat(c.number(args, "copies"));
    const fault = c.number(args, "fault");
    const total = strips * copies;
    if (total > 960) return c.fail("一次最多交付 960 条");
    // Only allocator-owned memory may be carried across outputReset().
    const alloc = c.allocator();
    const reuse: ?[]u8 = if (c.number(args, "reuse") == 1)
        alloc.alloc(u8, size) catch return c.fail("无法分配灰阶条")
    else
        null;
    defer if (reuse) |bytes| alloc.free(bytes);
    for (0..total) |step| {
        const copy = step % copies;
        const strip = step / copies;
        var name = "wedge-00.pgm".*;
        name[6] += @intCast(copy / 10);
        name[7] += @intCast(copy % 10);
        if (strip == 0 and !c.outputWrite(&name, 0, blank)) return null;
        const bytes = reuse orelse (c.buffer(size) orelse return null).bytes;
        pattern(bytes, phase, copy, strip);
        if (!c.outputWrite(&name, blank.len + strip * size, bytes)) return null;
        if (strip + 1 == strips and !c.outputWrite(&name, 0, &header(strips))) return null;
        if (!c.outputReset()) return null;
        if (!c.progress(@as(f64, @floatFromInt(step + 1)) / @as(f64, @floatFromInt(total)), "正在写入灰阶条")) return null;
        if (step == total / 2) {
            if (fault == 1) return c.fail("模拟批次中途失败");
            if (fault == 2 and !c.outputWrite("gap.txt", 1, "x")) return null;
        }
    }
    return values;
}
