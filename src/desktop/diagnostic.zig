//! A failure survives the request arena. Only opening the detail sheet
//! measures and wraps the full text, even for a very long field path.
const std = @import("std");
const ui = @import("nanoui").ui;
const theme = @import("inspector").theme;
const ctl = @import("controls.zig");
const errors = @import("errors.zig");
const S = []const u8;
const heap = std.heap.c_allocator;

pub const Notice = struct {
    bytes: std.ArrayList(u8) = .empty,
    expanded: bool = false,
    button_id: u64 = 0,
    // When the short explanation hides the plugin call chain, keep the
    // original diagnostic immediately after it for the detailed view.
    short: ?usize = null,

    pub fn deinit(self: *Notice) void {
        self.bytes.deinit(heap);
        self.* = .{};
    }

    pub fn clear(self: *Notice) void {
        self.bytes.clearRetainingCapacity();
        self.expanded = false;
        self.button_id = 0;
        self.short = null;
    }

    pub fn text(self: *const Notice) S {
        return self.bytes.items[0 .. self.short orelse self.bytes.items.len];
    }

    pub fn set(self: *Notice, value: S) void {
        if (self.short == null and std.mem.eql(u8, self.text(), value)) return;
        self.print("{s}", .{value});
    }

    pub fn print(self: *Notice, comptime fmt: S, args: anytype) void {
        self.clear();
        self.bytes.print(heap, fmt, args) catch {
            self.bytes.clearRetainingCapacity();
            self.bytes.appendSlice(heap, "内存不足，无法显示诊断") catch {};
        };
    }

    pub fn failure(self: *Notice, a: std.mem.Allocator, err: anyerror, detail: S) void {
        const summary = errors.message(a, err, detail);
        if (detail.len == 0 or std.mem.indexOf(u8, summary, detail) != null)
            return self.set(summary);
        if (self.short != null and std.mem.eql(u8, self.text(), summary) and
            std.mem.eql(u8, self.bytes.items[self.short.? + 1 ..], detail)) return;
        self.print("{s}\n{s}", .{ summary, detail });
        if (self.bytes.items.len == summary.len + 1 + detail.len) self.short = summary.len;
    }

    /// The panel checks for clicks outside a field before its footer draws.
    /// Use the actual target of this press so it cannot resubmit the draft.
    pub fn handling(self: *const Notice, c: *ui.Context) bool {
        const id = self.button_id;
        return self.expanded or (id != 0 and ((c.input.pressed and c.hot == id) or c.active == id or c.input.a11y_press == id));
    }

    /// The owner supplies any fallback explanation while it has a failure
    /// without a separate message, for example a failed inspector layout.
    pub fn show(self: *Notice, c: *ui.Context, comptime scope: S, summary: S, detail: ?S) void {
        const ink = theme.palette(c);
        const label = ui.div(c).w(0).grow().clip();
        // Do not shape a multi-kilobyte string just to paint the status bar.
        var end: usize = @min(256, summary.len);
        if (std.mem.indexOfAny(u8, summary[0..end], "\r\n")) |at| end = at;
        while (end > 0 and end < summary.len and summary[end] & 0xc0 == 0x80) end -= 1;
        const brief = if (end == summary.len) summary else c.print("{s}…", .{summary[0..end]});
        ui.text(c, brief, theme.tint(ink.detail, ink.error_text));
        label.end();
        self.button_id = c.peekId("详情");
        const opening = ctl.button(c, "详情", .{ .target = ctl.target(scope, "diagnostic") });
        if (opening) self.expanded = true;
        if (!self.expanded) return;
        if (theme.dismissModal(c)) {
            self.expanded = false;
            c.changed = true;
            return;
        }
        const full = detail orelse self.bytes.items;
        const width = @max(1, @min(c.size.w - 32, 660));
        const style: ui.TextStyle = .{ .size = 13, .color = ink.text };
        const lines = c.text.wrap(full, style, @max(1, width - 68));
        const pitch = 22;
        const extent: f32 = @floatFromInt(lines.len * pitch);
        const height = @max(1, @min(c.size.h - 40, @max(154, @min(extent + 100, 460))));
        const card = ui.div(c).fixed().offset((c.size.w - width) / 2, (c.size.h - height) * 0.42).size(width, height).layer(9).occlude().shadowLg();
        const face = theme.surface(card, .panel, 12, null);
        defer face.end();
        _ = face.content.p(16).gap(12).clip();
        const header = ui.div(c).wFull().row().itemsCenter().gap(6);
        const title = ui.div(c).grow().row().itemsCenter().gap(7).clip();
        ui.icon(c, "exclamationmark.triangle", .{ .size = 15, .color = ink.error_text });
        ui.text(c, "错误详情", ink.title);
        title.end();
        const first = ctl.button(c, "首行", .{ .target = ctl.target("diagnostic", "first") });
        const last = ctl.button(c, "末尾", .{ .target = ctl.target("diagnostic", "last") });
        const close = ctl.button(c, "关闭", .{ .primary = true, .target = ctl.target("diagnostic", "close") });
        header.end();
        if (close) {
            self.expanded = false;
            return;
        }
        const box = theme.surface(ui.div(c).grow().wFull(), .well, 7, null);
        defer box.end();
        _ = box.content.clip().p(10);
        var list = ui.list(c, .{ .count = lines.len, .row_height = pitch, .overscan = 1, .scroll_to = if (first or opening) 0 else if (last) extent else null });
        defer list.end();
        while (list.next()) |i| {
            const line = lines[i];
            const row = ui.div(c).wFull().h(pitch).justifyCenter().clip();
            defer row.end();
            // Shaping trims whitespace at wrap points. Keep the exact bytes
            // (including any newline) in the accessible text.
            const after = if (i + 1 < lines.len) lines[i + 1].start else full.len;
            ui.access.describe(c, row.index, .{
                .role = .static_text,
                .label = "诊断行",
                .value = full[line.start..after],
                .target = .{ .scope = "diagnostic", .action = "line", .id = c.print("diagnostic/line/{d}", .{i}) },
            });
            ui.text(c, full[line.start..line.end], style);
        }
    }
};
