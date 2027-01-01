//! Desktop navigation keeps the exact request behind each offered choice.
//! The referencing provider resolves positions. The session owns history.
const std = @import("std");
const ui = @import("nanoui").ui;
const theme = @import("inspector").theme;
const Precision = @import("inspector").bindings.Precision;
const ctl = @import("../controls.zig");
const Ruler = @import("ruler.zig").Ruler;
const host = @import("session");
const j = host.j;
const S = j.S;
const Arena = std.heap.ArenaAllocator;

pub const Step = struct {
    source: ?i64 = null,
    path: S = "",
    revision: i64,
    t: f64,
    position: j.V = j.empty,
    generation: ?u64 = null,
    sync: bool = false,
    choice: ?usize = null,
    open_only: bool = false,

    pub fn request(self: Step, a: j.A) !j.V {
        var q = j.empty;
        if (self.source != null or self.sync) try q.object.put(a, "position", self.position);
        if (self.source != null) {
            if (self.open_only) try q.object.put(a, "openOnly", .{ .bool = true });
        } else if (self.sync) try q.object.put(a, "sync", .{ .bool = true });
        if (self.choice) |i| try q.object.put(a, "choice", j.int(@intCast(i)));
        return q;
    }
};

fn numeric(value: j.V, key: ?S) ?j.V {
    const n = j.get(value, key orelse return null) orelse return null;
    return switch (n) {
        .integer => n,
        .float => if (std.math.isFinite(n.float)) n else null,
        else => null,
    };
}

fn seconds(value: j.V) f64 {
    return if (value == .integer) @floatFromInt(value.integer) else value.float;
}

fn time(c: *ui.Context, value: j.V, precision: ?Precision) S {
    const t = seconds(value);
    const label = if (precision) |p| Ruler.clock(c, t, p) else Ruler.label(c, t, true);
    return if (std.mem.findScalar(u8, label, ':') == null) c.print("{s} 秒", .{label}) else label;
}

/// Sort a scratch column, never the candidates. The choice index is part of
/// the reference request. Times and interval ends share one unit and scale.
fn scale(a: j.A, positions: []const j.V, fields: []const S, places: u8) !Precision {
    var p = Precision.prefer(places);
    var column: std.ArrayList(f64) = .empty;
    for (positions) |position| for (fields) |name| {
        if (numeric(try j.field(position, "position"), name)) |v| try column.append(a, seconds(v));
    };
    std.mem.sort(f64, column.items, {}, std.sort.asc(f64));
    var previous: f64 = 0;
    for (column.items) |value| {
        p.distinguish(previous, value);
        p.distinguish(@abs(value), 0);
        previous = value;
    }
    return p;
}

const Titles = std.StringHashMapUnmanaged(bool);

fn describe(c: *ui.Context, item: j.V, titles: Titles, cursor: ?S, timing: Precision, horizontal: Precision, vertical: Precision) !S {
    const position = try j.field(item, "position");
    const title = j.str(item, "label") catch "";
    const branch = j.str(item, "branch") catch "";
    var summary: S = if (numeric(position, cursor)) |v| blk: {
        const t = time(c, v, timing);
        break :blk if (numeric(position, "until")) |end|
            c.print("{s} 至 {s}", .{ t, time(c, end, timing) })
        else
            t;
    } else "";
    // A plugin-defined position can be an arbitrarily long object. Put its
    // human labels first. Keep the original values for the tooltip and action.
    const custom = summary.len == 0;
    if (custom) summary = title;
    if (!custom and title.len != 0) summary = c.print("{s}   ·   {s}", .{ summary, title });
    if (branch.len != 0 and !j.eq(title, branch) and (titles.get(title) orelse true)) {
        summary = if (summary.len == 0) branch else if (title.len == 0) c.print("{s}   ·   {s}", .{ summary, branch }) else c.print("{s} ({s})", .{ summary, branch });
    }
    if (custom) {
        const raw = try std.json.Stringify.valueAlloc(c.alloc(), position, .{});
        summary = if (summary.len == 0) raw else c.print("{s}   ·   {s}", .{ summary, raw });
    }
    if (j.get(item, "member")) |member| {
        summary = c.print("{s}   ·   {s}/{s}", .{ summary, try j.str(member, "collection"), try j.str(member, "key") });
    }
    if (numeric(position, cursor) != null) if (numeric(position, "x")) |x| if (numeric(position, "y")) |y| {
        var bx: Precision.Buffer = undefined;
        var by: Precision.Buffer = undefined;
        summary = c.print("{s}   ·   ({s}, {s}) px", .{ summary, horizontal.render(&bx, seconds(x)), vertical.render(&by, seconds(y)) });
    };
    return summary;
}

pub const Dialog = struct {
    owner: Arena = .init(std.heap.page_allocator),
    step: Step,
    cursor: ?S,
    kind: enum { paths, positions, missing },
    rows: []const S,
    pub const Result = union(enum) { idle, cancel, go: Step };

    pub fn init(step: Step, cursor: ?S, paths: []const S, positions: []const j.V, c: *ui.Context) !Dialog {
        var dialog = Dialog{ .step = step, .cursor = null, .kind = if (paths.len != 0) .paths else if (positions.len != 0) .positions else .missing, .rows = &.{} };
        errdefer dialog.deinit();
        const a = dialog.owner.allocator();
        if (cursor) |key| dialog.cursor = try a.dupe(u8, key);
        dialog.step.path = try a.dupe(u8, step.path);
        dialog.step.position = try j.clone(a, step.position);
        const rows = try a.alloc(S, paths.len + positions.len);
        for (paths, 0..) |path, i| rows[i] = try a.dupe(u8, path);
        const timing = if (cursor) |key| try scale(c.alloc(), positions, &.{ key, "until" }, 3) else Precision.prefer(3);
        const horizontal = try scale(c.alloc(), positions, &.{"x"}, 2);
        const vertical = try scale(c.alloc(), positions, &.{"y"}, 2);
        var titles: Titles = .empty;
        for (positions) |position| {
            const title = j.str(position, "label") catch continue;
            const slot = try titles.getOrPut(c.alloc(), title);
            slot.value_ptr.* = slot.found_existing;
        }
        for (positions, 0..) |position, i| rows[i] = try a.dupe(u8, try describe(c, position, titles, cursor, timing, horizontal, vertical));
        dialog.rows = rows;
        return dialog;
    }

    pub fn deinit(self: *Dialog) void {
        self.owner.deinit();
    }

    pub fn show(self: *Dialog, c: *ui.Context) !Result {
        const ink = theme.palette(c);
        ui.key(c, "navigation");
        if (theme.dismissModal(c)) return .cancel;
        // Position choices can include an interval, a branch, a member and
        // coordinates together. Very long labels remain available on hover.
        const width = @min(c.size.w - 48, if (self.kind == .positions) @as(f32, 640) else 500);
        const rows: f32 = @floatFromInt(@min(self.rows.len, 8));
        const height = @min(c.size.h - 60, @max(156, 110 + rows * 44));
        const card = ui.div(c).fixed().offset((c.size.w - width) / 2, (c.size.h - height) * 0.42).size(width, height).layer(9).occlude().shadowLg();
        const face = theme.surface(card, .panel, 12, null);
        defer face.end();
        _ = face.content.clip().p(18).gap(10);
        {
            const bar = ui.div(c).wFull().row().itemsCenter().gap(10);
            defer bar.end();
            const title: S = switch (self.kind) {
                .paths => "选择要进入的引用",
                .positions => if (self.step.sync) "选择返回位置" else "选择来源位置",
                .missing => "当前位置没有对应的来源位置",
            };
            ui.text(c, title, ink.title);
            ui.spacer(c);
            if (ctl.button(c, "取消", .{ .target = ctl.target("navigation", "cancel") })) return .cancel;
        }
        var step = self.step;
        const current = if (numeric(step.position, self.cursor)) |v| time(c, v, null) else try std.json.Stringify.valueAlloc(c.alloc(), step.position, .{});
        if (self.kind == .missing) {
            ui.text(c, c.print("可直接打开来源，返回时恢复到 {s}。", .{current}), ink.detail);
            if (ctl.button(c, "直接打开来源", .{ .primary = true, .target = ctl.target("navigation", "openOnly") })) {
                step.open_only = true;
                step.path = try c.alloc().dupe(u8, step.path);
                step.position = try j.clone(c.alloc(), step.position);
                return .{ .go = step };
            }
            return .idle;
        }
        ui.text(c, c.print("当前位置   {s}", .{current}), ink.detail);
        const list = ui.div(c).wFull().grow().gap(6).scrollY();
        defer list.end();
        for (self.rows, 0..) |text, i| {
            // Activating a row releases the dialog before the frame is drawn.
            const label = try c.alloc().dupe(u8, text);
            const id = c.print("navigation/choice/{d}", .{i});
            ui.key(c, id);
            const row = ui.div(c).h(38).wFull().row().gap(12).itemsCenter().px(10).rounded(6).clip().control().tooltip(label, .{});
            defer row.end();
            const it = c.interact(row.index, .{ .focusable = true });
            theme.row(row, it, false);
            ui.access.describe(c, row.index, .{ .role = .button, .label = label, .target = .{ .scope = "navigation", .action = "choice", .id = id } });
            ui.text(c, c.print("{d}", .{i + 1}), ink.detail);
            var style = ink.body;
            style.tabular = true;
            ui.text(c, label, style);
            ui.spacer(c);
            ui.icon(c, "chevron.right", .{ .frame = 16, .size = 12, .color = ink.quiet });
            if (it.clicked) {
                if (self.kind == .paths) step.path = label else step.choice = i;
                step.path = try c.alloc().dupe(u8, step.path);
                step.position = try j.clone(c.alloc(), step.position);
                return .{ .go = step };
            }
        }
        return .idle;
    }
};
