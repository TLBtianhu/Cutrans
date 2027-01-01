//! A single encoder serves both a file job and an asset proposal. File jobs
//! buffer small records, forward large blocks and may backpatch earlier bytes.
const std = @import("std");
const ct = @import("cutrans");
const Writer = @This();
const block = 64 * 1024;

call: ct.Call,
name: ct.String,
asset_limit: usize = std.math.maxInt(usize),
sent: usize = 0,
pending: std.ArrayList(u8) = .empty,
failed: bool = false,
reason: ct.String = "写入文件失败",

pub fn deinit(w: *Writer) void {
    w.pending.deinit(w.call.allocator());
}

pub fn pos(w: *const Writer) usize {
    return w.sent + w.pending.items.len;
}

fn send(w: *Writer, data: []const u8) void {
    if (w.failed or data.len == 0) return;
    if (!w.call.outputWrite(w.name, w.sent, data)) {
        w.failed = true;
        return;
    }
    w.sent += data.len;
}

pub fn flush(w: *Writer) void {
    if (!w.call.exporting() or w.failed) return;
    w.send(w.pending.items);
    w.pending.clearRetainingCapacity();
}

pub fn take(w: *Writer, n: usize) ?[]u8 {
    if (w.failed) return null;
    if (w.call.exporting()) {
        if (w.pending.items.len + n > block) w.flush();
        if (w.failed) return null;
    } else if (n > w.asset_limit - w.pending.items.len) {
        w.failed = true;
        w.reason = "超过素材大小上限，请改用导出到目录";
        return null;
    }
    return w.pending.addManyAsSlice(w.call.allocator(), n) catch {
        w.failed = true;
        w.reason = "无法分配输出缓冲区";
        return null;
    };
}

pub fn bytes(w: *Writer, data: []const u8) void {
    if (w.call.exporting() and data.len >= block) {
        w.flush();
        w.send(data);
        return;
    }
    @memcpy(w.take(data.len) orelse return, data);
}

pub fn int(w: *Writer, comptime T: type, value: T) void {
    const n = @bitSizeOf(T) / 8;
    const dst = w.take(n) orelse return;
    std.mem.writeInt(T, dst[0..n], value, .big);
}

pub fn patch(w: *Writer, at: usize, comptime T: type, value: T) void {
    if (w.failed) return;
    const n = @bitSizeOf(T) / 8;
    std.debug.assert(at + n <= w.pos());
    if (at >= w.sent) {
        std.mem.writeInt(T, w.pending.items[at - w.sent ..][0..n], value, .big);
    } else {
        if (at + n > w.sent) w.flush();
        var buf: [n]u8 = undefined;
        std.mem.writeInt(T, &buf, value, .big);
        if (!w.failed and !w.call.outputWrite(w.name, at, &buf)) w.failed = true;
    }
}

pub fn finish(w: *Writer, values: ct.Value, field: ct.String) ct.Value {
    const c = w.call;
    w.flush();
    if (w.failed) return c.fail(w.reason);
    if (c.exporting()) return values;
    const data = c.buffer(w.pending.items.len) orelse return c.fail("无法分配素材缓冲区");
    @memcpy(data.bytes, w.pending.items);
    const id = c.store(w.name, data.value);
    if (id == 0) return c.fail("暂存素材失败");
    const next = c.clone(values) orelse return c.fail("无法保存素材引用");
    if (!c.putNumber(next, field, @floatFromInt(id))) return c.fail("无法保存素材引用");
    return next;
}
