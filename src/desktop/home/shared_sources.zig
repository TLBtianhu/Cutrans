//! One read per visible target and committed revision. Build the occurrence
//! graph on a worker and discard its exact selection on any revision change.
const std = @import("std");
const host = @import("session");
const j = host.j;
const ui = @import("nanoui").ui;
const theme = @import("inspector").theme;
const ctl = @import("../controls.zig");
const observation = @import("../observation.zig");

const Edge = struct {
    id: i64,
    from: i64,
    path: j.S,
    label: j.S,
    field: j.S,

    pub fn args(edge: Edge, a: j.A) !j.V {
        return j.obj(a, .{ .id = j.int(edge.id), .path = j.string(edge.path), .from = j.int(edge.from) });
    }

    fn target(edge: Edge, c: *ui.Context, action: j.S) ui.access.Target {
        return .{ .scope = "usage", .action = action, .id = c.print("usage/{s}/{d}{s}", .{ action, edge.id, edge.path }) };
    }
};

const Group = struct {
    list: std.ArrayList(Edge) = .empty,
};
const Groups = std.array_hash_map.Auto(i64, Group);
pub const Choice = union(enum) { close, wait, edit: Edge, copy: Edge, original: Edge };

pub const Shared = struct {
    active: i64 = 0,
    revision: i64 = -1,
    lane: observation.Lane = .{},
    held: ?*observation.Request = null,
    groups: Groups = .empty,
    count: usize = 0,
    open: bool = false,
    confirm: ?Edge = null,

    pub fn reset(self: *Shared) void {
        self.lane.cancel();
        if (self.held) |held| held.release();
        self.* = .{};
    }

    pub fn refresh(self: *Shared, c: *ui.Context, session: *host.Session, space: j.S, active: i64, revision: i64) !void {
        if (self.active != active or self.revision != revision) {
            self.reset();
            if (active == 0) return;
            try self.lane.submit(session, "graph.references", try j.obj(c.alloc(), .{
                .space = j.string(space),
                .id = j.int(active),
                .revision = j.int(revision),
            }), false);
            self.active = active;
            self.revision = revision;
        }
        const done = self.lane.poll(c) orelse return;
        self.held = done;
        const reply = done.result catch |err| switch (err) {
            error.StaleRevision, error.StaleInput, error.MissingSpace => return,
            else => return err,
        };
        const a = done.arena.allocator();
        for (try j.list(reply)) |row| {
            const from = try j.id(try j.field(row, "from"));
            const entry = try self.groups.getOrPut(a, from);
            if (!entry.found_existing) entry.value_ptr.* = .{};
            const edges = &entry.value_ptr.list;
            try edges.append(a, .{
                .id = try j.id(try j.field(row, "id")),
                .from = from,
                .path = try j.str(row, "path"),
                .label = try j.str(row, "label"),
                .field = try j.str(row, "field"),
            });
            if (edges.items.len == 2) self.count += 1;
        }
        c.changed = true;
    }

    pub fn paths(self: *const Shared, a: j.A, from: i64) ![]const j.S {
        const group = self.groups.get(from) orelse return error.MissingField;
        var found: std.ArrayList(j.S) = .empty;
        for (group.list.items) |edge| {
            if (self.active != edge.id) continue;
            // A numeric position is safe for the exact-revision copy but
            // cannot be used as a route that survives a reorder.
            var parts = std.mem.tokenizeScalar(u8, edge.path, '/');
            while (parts.next()) |part| if (std.ascii.isDigit(part[0])) return &.{};
            try found.append(a, edge.path);
        }
        return found.items;
    }

    pub fn badge(self: *Shared, c: *ui.Context, width: f32) void {
        if (self.count == 0) return;
        const current = self.groups.get(self.active) orelse Group{};
        const n = current.list.items.len;
        const label = if (n > 1) c.print("此合成由 {d} 处共用", .{n}) else c.print("{d} 个共用来源", .{self.count});
        if (ctl.button(c, label, .{ .icon = "link", .width = width, .target = ctl.target("usage", "open") })) self.open = true;
    }

    pub fn dialog(self: *Shared, c: *ui.Context, snapshot: j.V) !Choice {
        const ink = theme.palette(c);
        const a = c.alloc();
        ui.key(c, c.print("shared/{d}/{d}", .{ self.active, self.revision }));
        if (theme.dismissModal(c)) return .close;
        const width = @min(c.size.w - 70, 712);
        var rows: usize = 0;
        for (self.groups.values()) |group| {
            if (group.list.items.len > 1) rows += group.list.items.len + 1;
        }
        const height = @min(c.size.h - 98, 152 + 60 * @as(f32, @floatFromInt(@min(rows, 8))));
        const panel = ui.div(c).fixed().offset((c.size.w - width) / 2, (c.size.h - height) * 0.43).size(width, height).layer(9).occlude().shadowLg();
        const face = theme.surface(panel, .panel, 12, null);
        defer face.end();
        _ = face.content.clip().p(19).gap(12);
        {
            const header = ui.div(c).wFull().row().itemsCenter().gap(12);
            defer header.end();
            ui.icon(c, "link", .{ .frame = 19, .size = 16, .color = ink.accent });
            ui.text(c, "共用来源", ink.title);
            ui.text(c, c.print("修订 {d}", .{self.revision}), ink.detail);
            ui.spacer(c);
            if (ctl.button(c, "关闭", .{ .target = ctl.target("usage", "close") })) return .close;
        }
        ui.text(c, "改来源会影响下列所有位置。只想调整某一处的参数，请选「调整此处」。", ink.body);
        const list = ui.div(c).grow().wFull().scrollY().gap(8);
        defer list.end();
        for (self.groups.keys(), self.groups.values()) |from, group| {
            const items = group.list.items;
            if (items.len < 2) continue;
            const source = try j.comp(a, snapshot, from);
            const title = try j.str(source, "title");
            {
                ui.key(c, c.print("usage/{d}", .{from}));
                const bar = ui.div(c).wFull().h(44).row().itemsCenter().px(9).gap(8).rounded(7).bg(ink.accent.alpha(0.09));
                defer bar.end();
                const name = c.print("#{d}  {s}", .{ from, title });
                const text = ui.div(c).grow().clip().tooltip(name, .{});
                ui.text(c, name, theme.tint(ink.body, ink.accent));
                text.end();
                ui.text(c, c.print("{d} 处共用", .{items.len}), ink.detail);
                if (ctl.button(c, "编辑共同来源", .{ .target = .{ .scope = "usage", .action = "original", .id = c.print("usage/original/{d}", .{from}) } })) {
                    // The consumer may release the worker before this frame is painted.
                    var edge = items[0];
                    edge.path = try a.dupe(u8, edge.path);
                    return .{ .original = edge };
                }
            }
            for (items) |edge| {
                const owner = try j.comp(a, snapshot, edge.id);
                const who = c.print("#{d}  {s}   {s}", .{ edge.id, try j.str(owner, "title"), edge.label });
                const where = c.print("{s}  {s}", .{ edge.field, edge.path });
                ui.key(c, c.print("usage/{d}/{s}", .{ edge.id, edge.path }));
                const row = ui.div(c).wFull().h(52).px(10).row().itemsCenter().gap(8);
                defer row.end();
                const text = ui.div(c).grow().gap(4).clip().tooltip(c.print("{s}\n{s}", .{ who, where }), .{});
                ui.text(c, who, ink.body);
                ui.text(c, where, ink.detail);
                text.end();
                const check = if (self.confirm) |x| x.id == edge.id and j.eq(x.path, edge.path) else false;
                if (check) {
                    if (ctl.button(c, "取消", .{ .target = edge.target(c, "cancel") })) self.confirm = null;
                    if (ctl.button(c, "确认只改指此处", .{ .primary = true, .target = edge.target(c, "confirm") })) return .{ .copy = edge };
                } else {
                    if (ctl.button(c, "调整此处", .{ .target = edge.target(c, "edit") })) {
                        var borrowed = edge;
                        borrowed.path = try a.dupe(u8, edge.path);
                        return .{ .edit = borrowed };
                    }
                    if (ctl.button(c, "复制并改指", .{ .target = edge.target(c, "copy") })) self.confirm = edge;
                }
            }
        }
        if (self.confirm != null)
            ui.text(c, "将复制来源的参数，保留它的上游连接。确认后可一步撤销。", theme.tint(ink.detail, ink.selected));
        return .wait;
    }
};
