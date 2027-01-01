//! Workspace leaves have three independent identities. A key tracks the
//! mounted widget across layout changes, a named view holds shared state,
//! and a connection owns the widget's live observations and pointer input.
const std = @import("std");
const ui = @import("nanoui").ui;
const host = @import("session");
const j = host.j;
const Canvas = @import("../canvas.zig").Canvas;
const T = @import("inspector").theme;
const errors = @import("../errors.zig");
const heap = std.heap.c_allocator;

const Surface = struct {
    names: std.heap.ArenaAllocator,
    key: j.S,
    space: j.S,
    observer: j.S,
    view_id: j.S,
    actor: j.S,
    canvas: Canvas = .{},
    seen: bool = false,
    time: ?f64 = null,

    fn create(a: j.A, session: *host.Session, space: j.S, key: j.S, observer: j.S, view_id: j.S, serial: *u64, id: j.V, position: j.V) !*Surface {
        const s = try heap.create(Surface);
        errdefer heap.destroy(s);
        var names = std.heap.ArenaAllocator.init(heap);
        errdefer names.deinit();
        const own = names.allocator();
        const actor = try own.print("desktop-surface-{d}", .{serial.* + 1});
        var args = try j.obj(a, .{
            .space = j.string(space),
            .observer = j.string(observer),
            .viewId = j.string(view_id),
            ._client = j.string(actor),
        });
        var detail: ?j.S = null;
        const exists = session.views.generation(space, observer, view_id) != null;
        if (!exists) {
            try args.object.put(a, "id", id);
            try args.object.put(a, "position", position);
        }
        const local_key = try own.dupe(u8, key);
        const local_space = try own.dupe(u8, space);
        const local_observer = try own.dupe(u8, observer);
        const local_view = try own.dupe(u8, view_id);
        errdefer if (exists) session.disconnect(actor);
        _ = try session.call(a, if (exists) "view.attach" else "view.create", args, &detail);
        serial.* += 1;
        s.* = .{
            .key = local_key,
            .space = local_space,
            .observer = local_observer,
            .view_id = local_view,
            .actor = actor,
            .names = names,
        };
        return s;
    }

    fn destroy(s: *Surface, session: *host.Session) void {
        s.canvas.deinit();
        // Only this mount leaves. Other windows and attached clients may
        // still be editing the same view, even in this very layout.
        session.disconnect(s.actor);
        s.names.deinit();
        heap.destroy(s);
    }

    fn splitImage(s: *Surface, session: *host.Session, a: j.A, id: i64) !bool {
        const modules = session.modulesOf(s.space);
        const snapshot = session.borrow(s.space) orelse return error.MissingSpace;
        const comp = try j.comp(a, snapshot.value, id);
        const manifest = modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
        const spec = modules.format(try j.str(manifest, "projection")) orelse return error.UnknownFormat;
        return host.media.supportsSignal(spec);
    }

    fn draw(s: *Surface, c: *ui.Context, session: *host.Session, revision: i64, editor: ?j.S, player: ?j.S, aspect: f32, cursor: ?j.S) !void {
        // Copy scalars before entering Canvas. The view may be updated by
        // another connection while a layout provider runs outside the gate.
        const record = session.views.get(s.space, s.observer, s.view_id) orelse return error.MissingView;
        const id = record.id;
        const t = if (cursor) |key| @import("desk_views.zig").State.scalar(record.position, key, 0) else 0;
        if (id == 0) {
            s.canvas.deinit();
            s.time = null;
            return notice(c, "请选择合成");
        }
        if (s.time != t) {
            s.canvas.cancel();
            s.canvas.invalidate();
        }
        s.time = t;
        try s.canvas.show(c, .{
            .session = session,
            .space = s.space,
            .id = id,
            .revision = revision,
            .t = t,
            .observer = s.observer,
            .view_id = s.view_id,
            .actor = s.actor,
            .shared = true,
            .surface = c.print("image/{s}", .{s.key}),
            .editor = editor,
            .player = player,
            .aspect = aspect,
            .image_only = editor == null and player == null and try s.splitImage(session, c.alloc(), id),
        });
    }
};

fn notice(c: *ui.Context, message: j.S) void {
    const box = ui.div(c).absolute().sizeFull().p(8).center().clip();
    defer box.end();
    var style = T.palette(c).detail;
    style.wrap = true;
    style.text_align = .center;
    ui.text(c, message, style);
}

fn name(node: j.V, field: j.S) !j.S {
    const value = try j.str(node, field);
    if (value.len == 0 or std.mem.indexOfScalar(u8, value, 0) != null) return error.InvalidViewName;
    return value;
}

fn ratio(value: j.V) !f32 {
    const n: f32 = switch (value) {
        .float => @floatCast(value.float),
        .integer => @floatFromInt(value.integer),
        else => return error.InvalidCanvasBounds,
    };
    return if (n > 0 and std.math.isFinite(n)) n else error.InvalidCanvasBounds;
}

/// Validate the full declaration in the GUI tree, even when attaching to an
/// existing view (where the initial id and time would otherwise be ignored).
pub fn validate(node: j.V) !void {
    inline for (.{ "key", "observer", "viewId" }) |field| _ = try name(node, field);
    if (j.get(node, "editor") != null and j.get(node, "player") != null) return error.InvalidSurface;
    inline for (.{ "editor", "player", "cursor" }) |field| {
        if (j.get(node, field) != null) _ = try name(node, field);
    }
    if (j.get(node, "id")) |id| _ = try j.id(id);
    if (j.get(node, "aspect")) |aspect| _ = try ratio(aspect);
    if (j.get(node, "t") != null) return error.InvalidSurface;
    if (j.get(node, "position")) |pos| {
        if (pos != .object) return error.InvalidSurface;
    }
}

pub const Surfaces = struct {
    items: std.StringHashMapUnmanaged(*Surface) = .empty,

    pub fn begin(self: *Surfaces) void {
        var it = self.items.valueIterator();
        while (it.next()) |s| s.*.seen = false;
    }

    pub fn show(self: *Surfaces, c: *ui.Context, session: *host.Session, space: j.S, active: i64, revision: i64, node: j.V, serial: *u64) !void {
        const key = try j.str(node, "key");
        const observer = try j.str(node, "observer");
        const view_id = try j.str(node, "viewId");
        const editor = if (j.get(node, "editor")) |v| try j.text(v) else null;
        const player = if (j.get(node, "player")) |v| try j.text(v) else null;
        const cursor = if (j.get(node, "cursor")) |v| try j.text(v) else null;
        const aspect = if (j.get(node, "aspect")) |v| try ratio(v) else 0;

        ui.key(c, key);
        const region = ui.div(c).sizeFull().clip();
        defer region.end();
        if (self.items.get(key)) |old| {
            if (old.seen) return error.DuplicateKey;
            if (!j.eq(old.space, space) or !j.eq(old.observer, observer) or !j.eq(old.view_id, view_id) or
                !session.views.attached(.{ .space = space, .observer = observer, .view_id = view_id, .actor = old.actor }))
            {
                _ = self.items.remove(key);
                old.destroy(session);
            }
        }
        const surface = self.items.get(key) orelse blk: {
            // An empty workspace has no default target yet. Do not make a
            // new empty view that would mask the user's first selection.
            if (active == 0 and j.get(node, "id") == null and session.views.generation(space, observer, view_id) == null)
                return notice(c, "请选择合成");
            try self.items.ensureUnusedCapacity(heap, 1);
            const id = j.get(node, "id") orelse j.int(active);
            const created = Surface.create(c.alloc(), session, space, key, observer, view_id, serial, id, j.get(node, "position") orelse j.empty) catch |err| {
                if (err == error.MissingComposition) return notice(c, c.print("找不到合成 #{d}", .{try j.number(id)}));
                return notice(c, errors.message(c.alloc(), err, ""));
            };
            self.items.putAssumeCapacityNoClobber(created.key, created);
            break :blk created;
        };
        surface.seen = true;
        surface.draw(c, session, revision, editor, player, aspect, cursor) catch |err| {
            // A missing player or an unsupported target belongs to this
            // leaf. Siblings remain live and keep their pointer captures.
            const text = errors.message(c.alloc(), err, surface.canvas.reason());
            notice(c, c.print("{s}", .{text}));
            surface.canvas.deinit();
        };
    }

    pub fn end(self: *Surfaces, session: *host.Session) void {
        var it = self.items.valueIterator();
        while (it.next()) |slot| {
            const s = slot.*;
            if (s.seen) continue;
            _ = self.items.remove(s.key);
            s.destroy(session);
        }
    }

    pub fn presented(self: *Surfaces, c: *ui.Context) void {
        var it = self.items.valueIterator();
        while (it.next()) |s| s.*.canvas.presented(c);
    }

    pub fn deinit(self: *Surfaces, session: *host.Session) void {
        var it = self.items.valueIterator();
        while (it.next()) |s| s.*.destroy(session);
        self.items.deinit(heap);
        self.* = .{};
    }
};
