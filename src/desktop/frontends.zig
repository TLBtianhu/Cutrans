//! Adapter between replaceable LLVM services and the local NanoUI renderer.
//! All API calls take one snapshot, never a callback per widget or per row.
const std = @import("std");
const host = @import("session");
const ui = @import("nanoui").ui;
const j = host.j;
const S = j.S;
const V = j.V;
const Arena = std.heap.ArenaAllocator;
const Bindings = @import("workspace/desk_views.zig").Bindings;

const Counts = struct { calls: u64 = 0, ns: u64 = 0 };
pub const Stats = struct { gui: Counts = .{}, schema: Counts = .{}, canvas: Counts = .{} };
pub threadlocal var stats: Stats = .{};

/// Called with the session lock; returns with the same lock. Only value
/// snapshots and caller-owned inputs are allowed to survive this function.
fn execute(session: *host.Session, a: j.A, comptime key: S, input: V) !V {
    const start = host.monotonicNs();
    defer {
        const stat = &@field(stats, key);
        stat.calls += 1;
        stat.ns +|= host.monotonicNs() -| start;
    }
    const generation = session.library.changes;
    var detail: ?S = null;
    const reply = try host.services.dispatch(session, a, try j.obj(a, .{ .service = j.string(key), .input = input }), &detail);
    if (generation != session.library.changes) return error.ProviderChanged;
    return j.field(reply, "value");
}

pub const Route = struct {
    bytes: [127]u8 = @splat(0),
    len: u8 = 0,
    pub fn from(s: S) !Route {
        var id: Route = .{};
        if (s.len > id.bytes.len or !std.unicode.utf8ValidateSlice(s)) return error.InvalidRoute;
        @memcpy(id.bytes[0..s.len], s);
        id.len = @intCast(s.len);
        return id;
    }
    pub fn text(id: *const Route) S {
        return id.bytes[0..id.len];
    }
};
fn flag(v: V, field: S, fallback: bool) !bool {
    const t = j.get(v, field) orelse return fallback;
    return if (t == .bool) t.bool else error.ExpectedBoolean;
}
fn str(v: V, k: S) !S {
    const t = j.get(v, k) orelse return "";
    return j.text(t);
}
fn dimension(v: V, k: S, allow_zero: bool) !?f32 {
    if (j.get(v, k) == null) return null;
    const n = try Placement.number(v, k);
    if (n < 0 or (!allow_zero and n == 0) or n > 1e6) return error.InvalidDimension;
    return n;
}
pub const Node = struct {
    pub const Kind = enum { row, column, label, spacer, button, surface, outline, history, monitor, ruler, transport, properties, sourceText, collection, jobList, empty };
    kind: Kind,
    data: V,
    key: S = "",
    text: S = "",
    icon: S = "",
    selected: bool = false,
    primary: bool = false,
    badge: bool = false,
    width: ?f32 = null,
    height: ?f32 = null,
    gap: f32 = 0,
    padding: f32 = 0,
    chrome: bool = false,
    follow_monitor: bool = true,
    show_range: bool = true,
    children: []Node = &.{},
};
const Parser = struct {
    a: j.A,
    modules: ?*host.Modules = null,
    path: S = "root",
    count: usize = 0,
    keys: std.StringHashMapUnmanaged(void) = .empty,
    targets: std.StringHashMapUnmanaged(void) = .empty,
    tools: std.EnumSet(Node.Kind) = .empty,
    fps: ?f64 = null,

    fn parse(self: *Parser, v: V, path: S, depth: u32) anyerror!Node {
        self.path = path;
        if (depth > 32 or self.count >= 1024) return error.WorkspaceTooLarge;
        self.count += 1;
        const kind = std.meta.stringToEnum(Node.Kind, try j.str(v, "kind")) orelse return error.UnknownWidget;
        var n = Node{ .kind = kind, .data = v, .width = try dimension(v, "width", false), .height = try dimension(v, "height", false) };
        if (kind != .row and kind != .column and j.get(v, "children") != null) return error.UnexpectedChildren;
        if (kind == .button or kind == .surface) {
            n.key = try j.str(v, "key");
            if (n.key.len == 0 or (try self.keys.getOrPut(self.a, n.key)).found_existing) return error.DuplicateKey;
        }
        const target: S = switch (kind) {
            .button => n.key,
            .surface => try self.a.print("image/{s}", .{n.key}),
            .monitor => "image/stage",
            else => "",
        };
        if (target.len != 0 and (try self.targets.getOrPut(self.a, target)).found_existing) return error.DuplicateTarget;
        switch (kind) {
            .row, .column => {
                n.chrome = try flag(v, "chrome", false);
                n.gap = (try dimension(v, "gap", true)) orelse 0;
                n.padding = (try dimension(v, "padding", true)) orelse 0;
                const children = if (j.get(v, "children")) |cs| try j.list(cs) else &[_]V{};
                if (children.len > 1024 - self.count) return error.WorkspaceTooLarge;
                n.children = try self.a.alloc(Node, children.len);
                for (n.children, children, 0..) |*child, raw, i| child.* = try self.parse(raw, try self.a.print("{s}.children[{d}]", .{ path, i }), depth + 1);
            },
            .spacer => {},
            .label => n.text = try j.str(v, "text"),
            .button => {
                n.text = try j.str(v, "text");
                n.icon = try str(v, "icon");
                n.primary = try flag(v, "primary", false);
                n.selected = try flag(v, "selected", false);
                n.badge = j.eq(try str(v, "badge"), "jobs");
                var actions: usize = 0;
                inline for (.{ "to", "event" }) |k| if (j.get(v, k)) |r| {
                    _ = try Route.from(try j.text(r));
                    actions += 1;
                };
                if (j.get(v, "command")) |cmd| {
                    if ((try j.str(cmd, "op")).len == 0 or (j.get(cmd, "args") orelse j.empty) != .object) return error.InvalidCommand;
                    actions += 1;
                }
                if (actions != 1 or n.text.len == 0) return error.InvalidButton;
            },
            .surface => try @import("workspace/view_surface.zig").validate(v),
            else => {
                if (self.tools.contains(kind)) return error.DuplicateWidget;
                self.tools.insert(kind);
                if (kind == .ruler) {
                    if (n.height == null) n.height = 30;
                    if (j.get(v, "align")) |raw| {
                        const name = try j.text(raw);
                        n.follow_monitor = j.eq(name, "monitor");
                        if (!n.follow_monitor and !j.eq(name, "control")) return error.InvalidRulerAlignment;
                    }
                }
                if (kind == .transport) {
                    if (n.height == null) n.height = 52;
                    n.show_range = try flag(v, "range", true);
                }
                if (kind == .monitor) if (j.get(v, "fps")) |value| {
                    // The sampling grid uses f64 seconds, unlike pixel dimensions.
                    const fps: f64 = switch (value) {
                        .integer => @floatFromInt(value.integer),
                        .float => value.float,
                        else => return error.InvalidCanvasBounds,
                    };
                    if (!std.math.isFinite(fps)) return error.InvalidCanvasBounds;
                    if (fps <= 0 or fps > 1e6) return error.InvalidDimension;
                    self.fps = fps;
                };
            },
        }
        return n;
    }
};
pub const Plan = struct {
    bindings: Bindings = .{},
    root: ?Node = null,
    route: Route = .{},
    open_route: Route = .{},
    edit_route: Route = .{},
    chrome: bool = true,
    spacebar: bool = false,
    fps: ?f64 = null,
    tools: std.EnumSet(Node.Kind) = .empty,
    pub fn has(p: *const Plan, k: Node.Kind) bool {
        return p.tools.contains(k);
    }
    fn parse(parser: *Parser, v: V, input_route: Route) !Plan {
        var plan = Plan{
            .bindings = try Bindings.parse(parser.a, parser.modules, v, &parser.path),
            .chrome = try flag(v, "chrome", true),
            .spacebar = try flag(v, "spacebar", false),
            .route = if (j.get(v, "route")) |r| try Route.from(try j.text(r)) else input_route,
            .open_route = try Route.from(try str(v, "openRoute")),
            .edit_route = try Route.from(try str(v, "editRoute")),
        };
        plan.root = try parser.parse(try j.field(v, "root"), "root", 1);
        plan.tools = parser.tools;
        plan.fps = parser.fps;
        return plan;
    }
};

test "monitor frame rates retain the precision supplied by the GUI" {
    var arena = Arena.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var monitor = try j.obj(a, .{ .kind = j.string("monitor") });
    const read = struct {
        fn rate(alloc: j.A, node: V) !?f64 {
            var parser = Parser{ .a = alloc };
            const plan = try Plan.parse(&parser, try j.obj(alloc, .{ .root = node }), .{});
            return plan.fps;
        }
    }.rate;
    try std.testing.expect(try read(a, monitor) == null);
    try monitor.object.put(a, "fps", j.int(30));
    try std.testing.expectEqual(@as(f64, 30), (try read(a, monitor)).?);
    for ([_]f64{ 29.97, 30000.0 / 1001.0, 24000.0 / 1001.0 }) |fps| {
        try monitor.object.put(a, "fps", .{ .float = fps });
        try std.testing.expectEqual(fps, (try read(a, monitor)).?);
    }
    for ([_]i64{ -1, 0, 1_000_001 }) |bad| {
        try monitor.object.put(a, "fps", j.int(bad));
        try std.testing.expectError(error.InvalidDimension, read(a, monitor));
    }
    try monitor.object.put(a, "fps", .{ .float = std.math.nan(f64) });
    try std.testing.expectError(error.InvalidCanvasBounds, read(a, monitor));
}

pub const Workspace = struct {
    const Key = struct { w: f32, h: f32, dark: bool, id: i64, route: Route, generation: u64, source: u64 };
    key: ?Key = null,
    presentation: host.viewBindings.Presentation = .{},
    arena: Arena = .init(std.heap.page_allocator),
    plan: Plan = .{},
    cursor_changed: bool = false,
    event: Route = .{},
    generation: u64 = 0,
    problem: S = "",
    pub fn deinit(self: *Workspace) void {
        self.arena.deinit();
        self.* = .{};
    }
    pub fn get(self: *Workspace, session: *host.Session, c: *ui.Context, id: i64, route: Route, desk: anytype) !void {
        const source = std.hash.Wyhash.hash(std.hash.Wyhash.hash(0, desk.space), desk.view_key.text());
        var key = Key{ .source = source, .w = c.size.w, .h = c.size.h, .dark = c.theme.dark, .id = id, .route = route, .generation = session.library.changes };
        if (self.key) |cached| if (std.meta.eql(cached, key)) {
            if (self.presentation.choices.len == 0 or self.presentation.matches(desk.monitorSettings(self.presentation.editor))) return;
        };
        self.problem = "";
        const a = c.alloc();
        var presentation: host.viewBindings.Presentation = .{};
        const monitor = try desk.monitorDeclaration(c, &presentation);
        const value = try execute(session, a, "gui", try j.obj(a, .{
            .monitor = try j.clone(a, monitor),
            .width = V{ .float = key.w },
            .height = V{ .float = key.h },
            .id = j.int(id),
            .dark = V{ .bool = key.dark },
            .route = j.string(route.text()),
            .event = j.string(self.event.text()),
        }));
        // The old field name lives in the arena about to be reset. A resize
        // must not seek a playing transport back to its last published tick.
        const cursor = try a.dupe(u8, self.plan.bindings.cursor() orelse "");
        self.key = null;
        self.plan = .{};
        _ = self.arena.reset(.retain_capacity);
        const owned = self.arena.allocator();
        self.presentation = try presentation.clone(owned);
        var parser = Parser{ .a = owned, .modules = session.modulesOf(desk.space) };
        self.plan = Plan.parse(&parser, try j.clone(owned, value), route) catch |err| {
            const name = host.services.provider(&session.modules, a, "gui", null) catch "gui";
            self.problem = try owned.print("{s} · {s} · {s}", .{ name, parser.path, @errorName(err) });
            return err;
        };
        self.cursor_changed = !j.eq(cursor, self.plan.bindings.cursor() orelse "");
        self.event = .{};
        self.generation +%= 1;
        key.route = self.plan.route;
        self.key = key;
    }
};

pub fn resolve(value: *V, active: i64, revision: i64) void {
    switch (value.*) {
        .string => |s| {
            if (j.eq(s, "$active")) value.* = j.int(active) else if (j.eq(s, "$revision")) value.* = j.int(revision);
        },
        .object => |obj| for (obj.values()) |*x| resolve(x, active, revision),
        .array => |list| for (list.items) |*x| resolve(x, active, revision),
        else => {},
    }
}

/// The form runs with a pinned composition and no session lock. The manifest
/// and the measured viewport suffice. Never send a revision to the layout author.
pub const Form = struct {
    pub const Size = struct { width: f32 = 0, height: f32 = 0, dark: bool = false };
    pub const Layout = struct {
        node: ?V = null,
        bounded: S = "",
        segments: ?u8 = null,
    };
    const Entry = struct {
        size: Size = .{},
        digest: ?S = null,
        generation: u64 = 0,
        arena: Arena = .init(std.heap.page_allocator),
        layout: Layout = .{},
    };
    // Keep the two most recent panel geometries. A return from another
    // route rebinds the current values, never a retained widget or snapshot.
    entries: [2]Entry = .{ .{}, .{} },
    newest: usize = 0,
    issue: [4096]u8 = undefined,
    issue_len: usize = 0,
    pub fn problem(self: *const Form) S {
        return self.issue[0..self.issue_len];
    }
    pub fn deinit(self: *Form) void {
        for (&self.entries) |*entry| entry.arena.deinit();
        self.* = .{};
    }
    pub fn get(self: *Form, session: *host.Session, a: j.A, manifest: V, digest: S, override: ?V, size: Size) !Layout {
        self.issue_len = 0;
        var location: S = "layout";
        return self.evaluate(session, a, manifest, digest, override, size, &location) catch |err| {
            if (session.gate) |g| g.lockUncancelable(session.io);
            defer if (session.gate) |g| g.unlock(session.io);
            const name = host.services.provider(&session.modules, a, if (override != null) "gui" else "schema", null) catch "未绑定";
            const target = j.str(manifest, "name") catch "?";
            const text = std.fmt.bufPrint(&self.issue, "{s} · {s} · {s} · {s}", .{ name, target, @errorName(err), location }) catch "";
            self.issue_len = text.len;
            return err;
        };
    }
    fn evaluate(self: *Form, session: *host.Session, a: j.A, manifest: V, digest: S, override: ?V, size: Size, location: *S) !Layout {
        std.debug.assert(size.width > 0 and size.height > 0);
        if (override) |node| {
            try verifyLayout(a, manifest, node, location);
            return .{ .node = node };
        }
        var generation: u64 = 0;
        const response = blk: {
            if (session.gate) |g| g.lockUncancelable(session.io);
            defer if (session.gate) |g| g.unlock(session.io);
            generation = session.library.changes;
            for (&self.entries, 0..) |*entry, i| {
                const prev = entry.digest orelse continue;
                if (entry.generation != generation or !std.meta.eql(entry.size, size) or !j.eq(digest, prev)) continue;
                self.newest = i;
                return entry.layout;
            }
            break :blk try execute(session, a, "schema", try j.obj(a, .{
                .schema = try j.field(manifest, "schema"),
                .ui = j.get(manifest, "ui") orelse V.null,
                .actions = j.get(manifest, "actions") orelse V.null,
                .editors = j.get(manifest, "editors") orelse V.null,
                .plugin = try j.field(manifest, "name"),
                .width = V{ .float = size.width },
                .height = V{ .float = size.height },
                .dark = V{ .bool = size.dark },
            }));
        };
        const node = try j.field(response, "layout");
        location.* = "bounded";
        const bounded = if (j.get(response, "bounded")) |b| try j.text(b) else "";
        if (bounded.len != 0 and !j.eq(bounded, "slider") and !j.eq(bounded, "number") and !j.eq(bounded, "knob")) return error.InvalidWorkspace;
        location.* = "segments";
        const segments: ?u8 = if (j.get(response, "segments")) |s| blk: {
            const count = try j.number(s);
            if (count < 0 or count > 8) return error.InvalidWorkspace;
            break :blk @intCast(count);
        } else null;
        if (node != .null) try verifyLayout(a, manifest, node, location);
        const index = 1 - self.newest;
        const entry = &self.entries[index];
        entry.digest = null;
        _ = entry.arena.reset(.retain_capacity);
        const owned = entry.arena.allocator();
        entry.layout = .{
            .bounded = try owned.dupe(u8, bounded),
            .segments = segments,
            .node = if (node == .null) null else try j.clone(owned, node),
        };
        entry.digest = try owned.dupe(u8, digest);
        entry.generation = generation;
        entry.size = size;
        self.newest = index;
        return entry.layout;
    }
};
fn verifyLayout(a: j.A, manifest: V, node: V, location: *S) !void {
    var copy = try j.copy(a, manifest);
    try copy.object.put(a, "ui", node);
    try host.ui_schema.check(a, copy, location);
}

pub const Placement = struct {
    const Key = struct { w: f32, h: f32, aspect: f32, generation: u64 };
    key: ?Key = null,
    rect: ui.Rect = .{},
    fn number(v: V, k: S) !f32 {
        const n = try j.field(v, k);
        const x: f32 = switch (n) {
            .integer => @floatFromInt(n.integer),
            .float => @floatCast(n.float),
            else => return error.InvalidCanvasBounds,
        };
        if (!std.math.isFinite(x)) return error.InvalidCanvasBounds;
        return x;
    }
    pub fn get(self: *Placement, session: *host.Session, a: j.A, area: ui.Rect, aspect: f32) !ui.Rect {
        if (area.w <= 0 or area.h <= 0) return area;
        const key = Key{ .w = area.w, .h = area.h, .aspect = if (aspect > 0) aspect else area.w / area.h, .generation = session.library.changes };
        if (self.key == null or !std.meta.eql(self.key.?, key)) {
            const response = try execute(session, a, "canvas", try j.obj(a, .{
                .width = V{ .float = area.w },
                .height = V{ .float = area.h },
                .aspect = V{ .float = key.aspect },
            }));
            const r = ui.Rect{ .x = try number(response, "x"), .y = try number(response, "y"), .w = try number(response, "width"), .h = try number(response, "height") };
            if (r.w <= 0 or r.h <= 0 or r.x < 0 or r.y < 0 or r.x + r.w > area.w + 0.001 or r.y + r.h > area.h + 0.001) return error.InvalidCanvasBounds;
            self.key = key;
            self.rect = r;
        }
        var rect = self.rect;
        rect.x += area.x;
        rect.y += area.y;
        return rect;
    }
};
