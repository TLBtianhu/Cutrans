const ui = @import("nanoui").ui;
const host = @import("session");
const j = host.j;

/// A pending write must not be advertised as durable, even for a single frame.
pub fn label(c: *ui.Context, s: *host.Session, key: j.S) j.S {
    const owner = s.spaces.get(key) orelse return "已关闭";

    const v = s.persistence(c.alloc(), key) catch return "保存状态未知";
    const r = (j.get(v, "revision") orelse return "保存状态未知").integer;
    if (owner.environment.len == 0) return c.print("修订 {d} 仅在内存", .{r});
    const saved = (j.get(v, "savedRevision") orelse return "保存状态未知");
    if (saved != .integer) return "保存状态未知";
    if (j.get(v, "error")) |err| if (err == .string) return c.print("保存失败 · 已存至 {d} · {s}", .{ saved.integer, err.string });
    if ((j.get(v, "pending") orelse return "保存状态未知").bool) {
        c.frameIn(0.1);
        return c.print("修订 {d} 保存中 · 已存至 {d}", .{ r, saved.integer });
    }
    return c.print("修订 {d} 已保存", .{saved.integer});
}
