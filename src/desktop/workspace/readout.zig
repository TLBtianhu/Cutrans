//! A small, read-only summary of a value projection. No frame or plugin
//! buffers survive the evaluation. Nested collections show their size.
const std = @import("std");
const host = @import("session");
const j = host.j;
const ui = @import("nanoui").ui;
const observation = @import("../observation.zig");
const Lane = observation.Lane;
const ctl = @import("../controls.zig");
const theme = @import("inspector").theme;
const Writer = std.Io.Writer;
const allocator = std.heap.page_allocator;

const Document = host.media.pages.Document;
const page_size = 16384;

const Detail = struct {
    document: ?*Document = null,
    index: usize = 0,
    // A boundary falling inside a UTF-8 scalar moves back by at most 3 bytes.
    buffer: [page_size + 3]u8 = undefined,
    len: usize = 0,
    columns: usize = 0,
    starts: std.ArrayList(u32) = .empty,
    reset: bool = false,

    fn clear(self: *Detail) void {
        if (self.document) |doc| doc.release();
        self.document = null;
        self.len = 0;
        self.columns = 0;
    }

    fn select(self: *Detail, index: usize) !void {
        const doc = self.document.?;
        const offset = doc.boundaryBefore(index * page_size);
        const end = doc.boundaryBefore((index + 1) * page_size);
        self.len = (try doc.read(offset, self.buffer[0 .. end - offset])).len;
        self.columns = 0;
        self.index = index;
        self.reset = true;
    }

    // Bound each mono line by UTF-8 bytes. Full width characters take at
    // least two bytes. The wrap points are temporary, never object IDs.
    fn reflow(self: *Detail, width: f32) !void {
        const columns: usize = @intFromFloat(@max(8, (width - 46) / 8));
        if (columns == self.columns) return;
        self.starts.clearRetainingCapacity();
        const data = self.buffer[0..self.len];
        var i: usize = 0;
        while (i < data.len) {
            try self.starts.append(allocator, @intCast(i));
            var end = @min(data.len, i + columns);
            if (std.mem.findScalar(u8, data[i..end], '\n')) |n| {
                end = i + n + 1;
            } else {
                while (end < data.len and data[end] & 0xc0 == 0x80) end -= 1;
                if (end < data.len and data[end] == '\n') end += 1;
            }
            i = end;
        }
        self.columns = columns;
    }

    pub fn draw(self: *Detail, c: *ui.Context, width: f32) !void {
        const ink = theme.palette(c);
        const body = theme.surface(ui.div(c).sizeFull(), .well, 8, null);
        defer body.end();
        _ = body.content.p(10).gap(8).clip();
        const doc = self.document orelse {
            ui.text(c, "正在读取结果…", ink.detail);
            return;
        };
        const pages = std.math.divCeil(usize, doc.len, page_size) catch unreachable;
        const bar = ui.div(c).wFull().row().itemsCenter().gap(4);
        const title = ui.div(c).grow().clip();
        if (pages > 1) {
            const page = c.print("{d}/{d}", .{ self.index + 1, pages });
            ui.access.describe(c, title.index, .{ .role = .static_text, .label = "页码", .value = page, .target = ctl.target("result", "page") });
            ui.text(c, page, ink.section);
        } else ui.text(c, "只读结果", ink.section);
        title.end();
        const first = ctl.button(c, "首行", .{ .width = 40, .target = ctl.target("result", "first") });
        const back = pages > 1 and ctl.button(c, "上页", .{ .width = 40, .enabled = self.index > 0, .target = ctl.target("result", "previous") });
        const next = pages > 1 and ctl.button(c, "下页", .{ .width = 40, .enabled = self.index + 1 < pages, .target = ctl.target("result", "next") });
        const last = ctl.button(c, "末尾", .{ .width = 40, .target = ctl.target("result", "last") });
        bar.end();
        if (first or back or next or last) {
            try self.select(if (first) 0 else if (last) pages - 1 else if (back) self.index - 1 else self.index + 1);
        }
        try self.reflow(width);
        const count = self.starts.items.len;
        const height = 19;
        const scroll: ?f32 = if (last) @floatFromInt(count * height) else if (self.reset) 0 else null;
        self.reset = false;
        var list = ui.list(c, .{ .count = count, .row_height = height, .overscan = 1, .scroll_to = scroll });
        defer list.end();
        while (list.next()) |i| {
            const end = if (i + 1 < count) self.starts.items[i + 1] else self.len;
            // Closing the panel later in this frame must not free a line
            // that NanoUI is about to paint.
            const line = try c.alloc().dupe(u8, std.mem.trimEnd(u8, self.buffer[self.starts.items[i]..end], "\n"));
            const row = ui.div(c).wFull().h(height).clip();
            defer row.end();
            ui.access.describe(c, row.index, .{ .role = .static_text, .label = "结果行", .value = line, .target = .{ .scope = "result", .action = "line", .id = c.print("result/line/{d}", .{i}) } });
            ui.text(c, line, .{ .mono = true, .size = 12, .color = ink.text });
        }
    }
};

pub const Readout = struct {
    bytes: [256]u8 = undefined,
    len: usize = 0,
    failure: bool = false,
    work: Lane = .{},
    stale: bool = false,
    checked: ?i64 = null,
    detail: ?*Detail = null,

    pub fn expand(self: *Readout) !void {
        self.close();
        const page = try allocator.create(Detail);
        page.* = .{};
        self.detail = page;
    }

    pub fn close(self: *Readout) void {
        self.work.cancel();
        if (self.detail) |page| {
            page.clear();
            page.starts.deinit(allocator);
            allocator.destroy(page);
            self.detail = null;
        }
    }

    pub fn request(self: *Readout, c: *ui.Context, session: *host.Session, op: j.S, args: j.V) !void {
        self.work.cancel();
        self.stale = false;
        self.checked = null;
        if (self.detail) |page| {
            page.clear();
            self.len = 0;
            var input = try j.copy(c.alloc(), args);
            try input.object.put(c.alloc(), "valueRange", j.empty);
            try self.work.submit(session, op, input, true);
        } else try self.work.submit(session, op, args, false);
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
        if (self.detail) |page| {
            const doc = done.raw.document orelse return self.failed(error.ExpectedValue);
            page.document = doc.retain();
            page.select(0) catch |err| return self.failed(err);
            self.show(j.string(c.print("共 {d} 字节", .{doc.len})));
        } else self.show(j.get(result, "value") orelse result);
        if (j.get(result, "checkedRevision")) |r| self.checked = r.integer;
        c.changed = true;
    }

    pub fn text(self: *const Readout) j.S {
        return self.bytes[0..self.len];
    }

    pub fn failed(self: *Readout, err: anyerror) void {
        self.close();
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
