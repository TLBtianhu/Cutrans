//! A small, read-only summary of a value projection. No frame or plugin
//! buffers survive the evaluation. Nested collections show their size.
const std = @import("std");
const host = @import("session");
const j = host.j;
const ui = @import("nanoui").ui;
const Lane = @import("../observation.zig").Lane;
const Writer = std.Io.Writer;

pub const Readout = struct {
    bytes: [256]u8 = undefined,
    len: usize = 0,
    failure: bool = false,
    work: Lane = .{},
    stale: bool = false,
    checked: ?i64 = null,

    pub fn request(self: *Readout, c: *ui.Context, session: *host.Session, op: j.S, args: j.V) !void {
        self.work.cancel();
        self.stale = false;
        self.checked = null;
        try self.work.submit(session, op, args, false);
        self.collect(c);
    }

    pub fn collect(self: *Readout, c: *ui.Context) void {
        const done = self.work.poll(c) orelse return;
        defer done.release();
        if (done.obsolete()) {
            self.stale = true;
            return;
        }
        const result = done.result catch |err| return self.failed(err);
        if (j.get(result, "checkedRevision")) |r| self.checked = r.integer;
        self.show(j.get(result, "value") orelse result);
        c.changed = true;
    }

    pub fn text(self: *const Readout) j.S {
        return self.bytes[0..self.len];
    }

    pub fn failed(self: *Readout, err: anyerror) void {
        const message = @import("../errors.zig").describe(err);
        self.len = @min(message.len, self.bytes.len);
        while (!std.unicode.utf8ValidateSlice(message[0..self.len])) self.len -= 1;
        @memcpy(self.bytes[0..self.len], message[0..self.len]);
        self.failure = true;
    }

    pub fn show(self: *Readout, v: j.V) void {
        self.failure = false;
        var writer = Writer.fixed(self.bytes[0 .. self.bytes.len - "…".len]);
        render(&writer, v) catch {
            var n = writer.buffered().len;
            while (n > 0 and !std.unicode.utf8ValidateSlice(self.bytes[0..n])) n -= 1;
            self.len = n + "…".len;
            @memcpy(self.bytes[n..self.len], "…");
            return;
        };
        self.len = writer.buffered().len;
    }

    fn render(w: *Writer, v: j.V) Writer.Error!void {
        if (v != .object or v.object.count() == 0) return scalar(w, v);
        for (v.object.keys(), v.object.values(), 0..) |key, value, i| {
            if (i == 3) return w.writeAll("    …");
            if (i != 0) try w.writeAll("    ·    ");
            try w.print("{s}   ", .{key});
            try scalar(w, value);
        }
    }

    fn scalar(w: *Writer, v: j.V) Writer.Error!void {
        switch (v) {
            .integer => |n| try w.print("{d}", .{n}),
            .float => |n| try w.print("{d}", .{n}),
            .bool => |b| try w.writeAll(if (b) "是" else "否"),
            .string, .number_string => |s| try w.writeAll(s),
            .array => |list| try w.print("{d} 项", .{list.items.len}),
            .object => |map| try w.print("{d} 项", .{map.count()}),
            .null => try w.writeAll("—"),
        }
    }
};
