//! Read-only graph and plugin queries. An insertion is rehearsed on the
//! worker and the same steps are submitted only after an explicit choice.
const std = @import("std");
const host = @import("session");
const j = host.j;
const ui = @import("nanoui").ui;
const theme = @import("inspector").theme;
const ctl = @import("../controls.zig");
const observation = @import("../observation.zig");
const errors = @import("../errors.zig");
const Review = @import("content_review.zig").Review;

pub const Edge = struct {
    id: i64,
    from: i64,
    path: j.S,
    label: j.S,
    field: j.S,

    pub fn args(edge: Edge, a: j.A) !j.V {
        return j.obj(a, .{ .id = j.int(edge.id), .path = j.string(edge.path), .from = j.int(edge.from) });
    }

    pub fn target(edge: Edge, c: *ui.Context, action: j.S) ui.access.Target {
        return .{ .scope = "usage", .action = action, .id = c.print("usage/{s}/{d}{s}", .{ action, edge.id, edge.path }) };
    }
};

const Query = struct {
    lane: observation.Lane = .{},
    held: ?*observation.Request = null,

    fn reset(self: *Query) void {
        self.lane.cancel();
        if (self.held) |held| held.release();
        self.* = .{};
    }

    fn read(self: *Query, c: *ui.Context) ?j.V {
        if (self.held == null) self.held = self.lane.poll(c);
        const ink = theme.palette(c);
        const done = self.held orelse {
            ui.text(c, "正在核对引用…", ink.detail);
            return null;
        };
        return done.result catch |err| {
            const hint = errors.message(c.alloc(), err, done.detail orelse "");
            var style = theme.tint(ink.body, ink.error_text);
            style.wrap = true;
            ui.text(c, hint, style);
            return null;
        };
    }
};

pub const Details = struct {
    kind: enum { references, impact, insert } = .references,
    edge: Edge = undefined,
    graph: Query = .{},
    candidates: Query = .{},
    trial: Query = .{},
    selected: ?j.V = null,
    review: ?Review = null,

    pub fn reset(self: *Details) void {
        if (self.review) |*review| review.reset();
        self.graph.reset();
        self.candidates.reset();
        self.trial.reset();
        self.* = .{};
    }

    pub fn start(self: *Details, c: *ui.Context, session: *host.Session, space: j.S, revision: i64, edge: Edge, insert: bool) !void {
        self.reset();
        errdefer self.reset();
        self.edge = edge;
        self.kind = if (insert) .insert else .impact;
        const a = c.alloc();
        const source = try j.obj(a, .{ .space = j.string(space), .revision = j.int(revision), .id = j.int(edge.from) });
        if (insert) try self.candidates.lane.submit(session, "capabilities", source, false);
        // The graph of the source covers every use. The graph of a single
        // reference starts at its owner and names just its affected members.
        try self.graph.lane.submit(session, "impact", if (insert) try j.obj(a, .{
            .space = j.string(space),
            .revision = j.int(revision),
            .id = j.int(edge.id),
            .path = j.string(edge.path),
        }) else source, false);
        c.animationFrame();
    }

    pub fn back(self: *Details) void {
        if (self.review) |*review| {
            review.reset();
            self.review = null;
            return;
        }
        if (self.selected == null) return self.reset();
        self.trial.reset();
        self.selected = null;
    }

    pub fn show(self: *Details, c: *ui.Context, session: *host.Session, snapshot: j.V) !?j.V {
        const a = c.alloc();
        const ink = theme.palette(c);
        const edge = self.edge;
        const name = try j.str(try j.comp(a, snapshot, edge.from), "title");
        const graph = self.graph.read(c) orelse return null;
        const refs = try j.list(try j.field(graph, "references"));
        const nodes = try j.list(try j.field(graph, "nodes"));
        if (self.review) |*review| {
            try review.show(c, session, self.trial.held.?.args, nodes);
            return null;
        }
        if (self.kind == .impact) {
            ui.text(c, c.print("#{d} {s}  ·  可能影响 {d} 份合成，涉及 {d} 处引用", .{ edge.from, name, nodes.len -| 1, refs.len }), ink.body);
            ui.text(c, "按引用关系列出。某一帧是否变化，还取决于该帧实际取了哪些内容。", ink.detail);
            try showReferences(c, snapshot, refs, edge.from);
            return null;
        }
        const owner = try j.str(try j.comp(a, snapshot, edge.id), "title");
        const path = c.print("#{d} {s}  →  #{d} {s}  ·  {s}", .{ edge.from, name, edge.id, owner, edge.path });
        const title = ui.div(c).wFull().clip().tooltip(path, .{});
        ui.text(c, path, ink.body);
        title.end();
        const members = try j.list(try j.field(graph, "affected"));
        if (self.selected) |selected| {
            ui.text(c, c.print("插入「{s}」({s}) 后只改指这一处。可一步撤销。", .{ try j.str(selected, "title"), try j.str(selected, "plugin") }), ink.body);
            const trial = self.trial.read(c) orelse return null;
            if (!(try j.field(trial, "preview")).bool) return error.InvalidState;
            const summary = c.print("已通过预演  ·  另有 {d} 份下游合成  ·  需确认 {d} 项成员选择", .{ nodes.len -| 1, members.len });
            const info = ui.div(c).wFull().clip();
            ui.access.describe(c, info.index, .{ .role = .static_text, .label = summary, .target = ctl.target("usage", "summary") });
            ui.text(c, summary, theme.tint(ink.detail, ink.accent));
            info.end();
            if (members.len > 0) {
                ui.text(c, "这些选择将通过新合成读取同一目录。请核对是否仍要选用下列成员。", ink.detail);
                ui.key(c, "selections");
                var list = ui.list(c, .{ .count = members.len, .row_height = 48, .overscan = 1 });
                defer list.end();
                while (list.next()) |index| {
                    const item = members[index];
                    const id = try j.id(try j.field(item, "id"));
                    const field = try j.str(item, "path");
                    const label = c.print("#{d} {s}   ·   {s}", .{ id, try j.str(try j.comp(a, snapshot, id), "title"), field });
                    const value = c.print("{s}  /  {s}", .{ try j.str(item, "collection"), try j.str(item, "value") });
                    line(c, label, value, c.print("usage/member/{d}{s}", .{ id, field }));
                }
            } else if (refs.len != 0) {
                try showReferences(c, snapshot, refs, edge.id);
            } else ui.spacer(c);
            const actions = ui.div(c).row().wFull().gap(8).itemsCenter();
            defer actions.end();
            if (ctl.button(c, "对照前后内容", .{ .target = ctl.target("usage", "review") })) self.review = .{};
            ui.spacer(c);
            if (ctl.button(c, if (members.len > 0) "保留以上选择并插入" else "确认插入并改指", .{ .primary = true, .target = ctl.target("usage", "apply") })) {
                // The modal is released before submission. All steps and
                // identities must survive it, including the original revision.
                var args = try j.clone(a, self.trial.held.?.args);
                _ = args.object.orderedRemove("preview");
                return args;
            }
            return null;
        }
        const result = self.candidates.read(c) orelse return null;
        const consumers = try j.list(try j.field(result, "consumers"));
        ui.text(c, "选择一个可接在此处的处理插件。先用默认参数预演，确认后再打开新合成。", ink.detail);
        ui.key(c, "insertions");
        const list = ui.div(c).grow().wFull().scrollY().gap(6);
        defer list.end();
        var count: usize = 0;
        for (consumers) |candidate| {
            if (!(try j.field(candidate, "insertable")).bool) continue;
            count += 1;
            const plugin = try j.str(candidate, "plugin");
            const input = try j.str(candidate, "path");
            const key = c.print("usage/plugin/{s}{s}", .{ plugin, input });
            ui.key(c, key);
            const row = ui.div(c).wFull().h(54).row().itemsCenter().gap(8).px(10).rounded(7).bg(ink.accent.alpha(0.07));
            defer row.end();
            const words = ui.div(c).grow().clip().gap(4);
            ui.text(c, c.print("{s}", .{try j.str(candidate, "title")}), ink.body);
            ui.text(c, c.print("{s}  ·  {s}", .{ plugin, input }), ink.detail);
            words.end();
            if (ctl.button(c, "预演", .{ .target = .{ .id = key, .scope = "usage", .action = "preview" } })) {
                const args = try proposal(a, self.graph.held.?.args, edge, candidate, members);
                try self.trial.lane.submit(session, "transaction", args, false);
                self.selected = candidate;
                c.animationFrame();
            }
        }
        if (count == 0) ui.text(c, "已安装的插件中没有能在这里保留原格式和成员目录的处理插件。", ink.body);
        return null;
    }
};

fn proposal(a: j.A, graph: j.V, edge: Edge, candidate: j.V, members: []const j.V) !j.V {
    const path = try j.str(candidate, "path");
    if (path.len < 2 or path[0] != '/' or std.mem.findScalar(u8, path[1..], '/') != null) return error.InvalidPath;
    var initial = j.empty;
    try initial.object.put(a, path[1..], j.int(edge.from));
    var steps = std.json.Array.init(a);
    try steps.append(try j.obj(a, .{
        .op = j.string("create"),
        .as = j.string("inserted"),
        .plugin = try j.field(candidate, "plugin"),
        .values = initial,
    }));
    var change = try edge.args(a);
    try change.object.put(a, "op", j.string("rebind"));
    try change.object.put(a, "to", j.string("inserted"));
    try steps.append(change);
    var patches: std.array_hash_map.Auto(i64, std.json.Array) = .empty;
    for (members) |item| {
        const group = try patches.getOrPut(a, try j.id(try j.field(item, "id")));
        if (!group.found_existing) group.value_ptr.* = std.json.Array.init(a);
        try group.value_ptr.append(try j.obj(a, .{
            .op = j.string("replace"),
            .path = try j.field(item, "path"),
            .value = try j.field(item, "value"),
        }));
    }
    for (patches.keys(), patches.values()) |id, group|
        try steps.append(try j.obj(a, .{ .op = j.string("patch"), .id = j.int(id), .patches = j.V{ .array = group } }));
    return j.obj(a, .{
        .space = try j.field(graph, "space"),
        .revision = try j.field(graph, "revision"),
        .preview = j.V{ .bool = true },
        .steps = j.V{ .array = steps },
    });
}

fn line(c: *ui.Context, label: j.S, value: j.S, key: j.S) void {
    const ink = theme.palette(c);
    const row = ui.div(c).wFull().h(48).gap(4).px(8).clip().tooltip(c.print("{s}\n{s}", .{ label, value }), .{});
    defer row.end();
    ui.access.describe(c, row.index, .{ .role = .static_text, .label = label, .value = value, .target = .{ .scope = "usage", .action = "inspect", .id = key } });
    ui.text(c, label, ink.body);
    ui.text(c, value, ink.detail);
}

fn showReferences(c: *ui.Context, snapshot: j.V, refs: []const j.V, source: i64) !void {
    ui.key(c, "downstream");
    var list = ui.list(c, .{ .count = refs.len, .row_height = 48, .overscan = 1 });
    defer list.end();
    while (list.next()) |index| {
        const ref = refs[index];
        const id = try j.id(try j.field(ref, "id"));
        const from = try j.id(try j.field(ref, "from"));
        const path = try j.str(ref, "path");
        const title = try j.str(try j.comp(c.alloc(), snapshot, id), "title");
        const row = try j.str(ref, "label");
        const label = c.print("{s}  ·  #{d} {s}{s}", .{ if (from == source) "直接引用" else "间接引用", id, title, if (row.len != 0) c.print("  ·  {s}", .{row}) else "" });
        const value = c.print("来自 #{d}  ·  {s}  {s}", .{ from, try j.str(ref, "field"), path });
        line(c, label, value, c.print("usage/downstream/{d}{s}", .{ id, path }));
    }
}
