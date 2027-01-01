//! A mounted canvas holds one immutable image lease through presentation.
//! The session owns editor settings, observations and drafts. Workers only
//! retain the request and its input evidence.
const std = @import("std");
const ui = @import("nanoui").ui;
const host = @import("session");
const j = host.j;
const Arena = std.heap.ArenaAllocator;
const observe_ui = @import("observation.zig");
const Lane = observe_ui.Lane;
const ImagePlacement = @import("workspace/geometry.zig").Image;
const backing = std.heap.page_allocator;
const has_stream = @hasDecl(host, "frame_stream");
const has_frames = @hasField(host.Session, "frames");

pub const Args = struct {
    session: *host.Session,
    space: j.S,
    id: i64,
    revision: i64,
    observer: j.S,
    view_id: j.S,
    /// Connection that owns this stroke. Multiple surfaces can share a view.
    actor: j.S = "",
    shared: bool = false,
    editor: ?j.S = null,
    surface: ?j.S = null,
    player: ?j.S = null,
    t: f64 = 0,
    uses_time: bool = false,
    playing: bool = false,
    fps: ?f64 = null,
    seek_serial: u64 = 0,
    image_only: bool = false,
    /// An inspector mirroring this composition's draft into its fields.
    preview_fields: bool = false,
    aspect: f32 = 0,
    /// Pixels per point of the window. Only an editor is told.
    scale: f64 = 1,
    dark: bool = false,

    const Cadence = struct { t: f64, next_t: f64, step: f64 };

    pub fn cadence(args: Args) !?Cadence {
        if (!args.playing) return null;
        const fps = args.fps orelse return null;
        if (!std.math.isFinite(fps) or fps <= 0) return error.InvalidFrameRate;
        // Match the signed [i/fps, (i+1)/fps) boundaries sent to the renderer.
        // Multiplication can round an exact successor down (4.1 * 30), or
        // round the instant just before a boundary up to the next index.
        const i = @floor(args.t * fps);
        var t = i / fps;
        var next = (i + 1) / fps;
        if (args.t < t) {
            next = t;
            t = (i - 1) / fps;
        } else if (args.t >= next) {
            t = next;
            next = (i + 2) / fps;
        }
        const step = 1 / fps;
        if (!std.math.isFinite(t) or !std.math.isFinite(next) or !std.math.isFinite(step) or next <= t)
            return error.InvalidFrameRate;
        return .{ .t = t, .next_t = next, .step = step };
    }

    fn sameName(a: ?j.S, b: ?j.S) bool {
        if (a == null or b == null) return a == null and b == null;
        return j.eq(a.?, b.?);
    }

    fn sameTarget(a: Args, b: Args) bool {
        return a.aspect == b.aspect and a.image_only == b.image_only and a.preview_fields == b.preview_fields and
            a.session == b.session and a.id == b.id and j.eq(a.space, b.space) and
            a.shared == b.shared and j.eq(a.actor, b.actor) and j.eq(a.observer, b.observer) and j.eq(a.view_id, b.view_id) and
            sameName(a.editor, b.editor) and sameName(a.player, b.player) and sameName(a.surface, b.surface);
    }

    fn snapshot(args: Args, a: j.A) !Args {
        var copy = args;
        copy.space = try a.dupe(u8, args.space);
        copy.observer = try a.dupe(u8, args.observer);
        copy.view_id = try a.dupe(u8, args.view_id);
        copy.actor = try a.dupe(u8, args.actor);
        if (args.editor) |s| copy.editor = try a.dupe(u8, s);
        if (args.surface) |s| copy.surface = try a.dupe(u8, s);
        if (args.player) |s| copy.player = try a.dupe(u8, s);
        return copy;
    }

    fn sampleRequest(args: Args, a: j.A, width: u32, height: u32) !j.V {
        var req = try j.obj(a, .{ .width = j.int(width), .height = j.int(height) });
        if (args.uses_time) try req.object.put(a, "t", .{ .float = args.t });
        if (args.image_only) try req.object.put(a, "signal", j.string("image"));
        if (args.editor != null) try req.object.put(a, "scale", .{ .float = args.scale });
        return req;
    }

    fn target(args: Args, a: j.A) !j.V {
        var data = try j.obj(a, .{ .space = j.string(args.space), .id = j.int(args.id) });
        if (args.editor) |s| {
            if (args.actor.len != 0) try data.object.put(a, "_client", j.string(args.actor));
            try data.object.put(a, "editor", j.string(s));
            try data.object.put(a, "observer", j.string(args.observer));
            try data.object.put(a, "viewId", j.string(args.view_id));
        }
        if (args.player) |s| try data.object.put(a, "player", j.string(s));
        return data;
    }
};

const Sample = struct { x: f64, y: f64, pressure: f64 };
const Phase = enum { down, drag, up, cancel };
const PointEvent = struct { phase: Phase, point: Sample };

pub const bgra = observe_ui.bgra;
pub const ObservationPool = observe_ui.Pool;

pub const Canvas = struct {
    placement: @import("frontends.zig").Placement = .{},
    names: Arena = .init(backing),
    bound: ?Args = null,
    picture: ?host.media.Image = null,
    // The worker releases its result before the next GUI presentation.
    // Keep optional in-image hit geometry for exactly this image's life.
    target_arena: Arena = .init(backing),
    sampled: ?j.V = null,
    plot: ?j.V = null,
    /// Local layout only. Never retain a window rectangle with the source image.
    monitor: ?ui.access.Plot = null,
    generation: ?u64 = null,
    settings_generation: u64 = 0,
    directory: ?host.frames_api.Directory = null,
    offer: ?struct {
        image: host.media.Image,
        revision: i64,
        t: f64,
        scale: f64,
        seek_serial: u64,
    } = null,
    drawn: ?struct { frame: u64, slot: usize, node: u64 } = null,
    published_mark: u64 = 0,
    frames: if (has_stream) host.frame_stream.Stream else struct {} = .{},
    watch_mark: u64 = 0,
    paint: Lane = .{},
    pointer_work: Lane = .{},
    points: std.ArrayList(PointEvent) = .empty,
    released: bool = false,
    /// True only in the show call that accepted a successful pointer up.
    committed: bool = false,
    stamp: u64 = 0,
    width: u32 = 0,
    height: u32 = 0,
    observation: ?i64 = null,
    last: ?Sample = null,
    draft: Arena = .init(backing),
    values: ?j.V = null,
    dirty: bool = true,
    /// What the plugin or the host said about the last failure.
    why: [360]u8 = undefined,
    why_len: usize = 0,

    pub fn deinit(self: *Canvas) void {
        self.cancel();
        self.dropOffer();
        if (has_stream) observe_ui.retire(&self.frames);
        self.points.deinit(backing);
        self.names.deinit();
        self.draft.deinit();
        self.clearImage();
        self.target_arena.deinit();
        self.* = .{};
    }

    pub fn active(self: *const Canvas) bool {
        return self.last != null;
    }

    /// An inspector may have already built rows from these values when the
    /// canvas receives the next drag sample in the very same frame.
    pub fn previewValues(self: *const Canvas, a: j.A) !?j.V {
        return if (self.values) |v| try j.clone(a, v) else null;
    }

    fn note(self: *Canvas, text: j.S) void {
        var n = @min(text.len, self.why.len);
        while (n > 0 and !std.unicode.utf8ValidateSlice(text[0..n])) n -= 1;
        @memcpy(self.why[0..n], text[0..n]);
        self.why_len = n;
    }

    pub fn reason(self: *const Canvas) j.S {
        return self.why[0..self.why_len];
    }

    pub fn invalidate(self: *Canvas) void {
        self.dirty = true;
    }

    /// Call before removing the widget or switching the containing panel.
    pub fn cancel(self: *Canvas) void {
        // If a later control cancels this canvas in the same build pass,
        // its texture still belongs to NanoUI through the end of the frame.
        if (self.drawn == null) self.dropOffer();
        self.drawn = null;
        if (has_stream) self.frames.cancel();
        if (self.paint.task != null) self.invalidate();
        self.paint.cancel();
        self.pointer_work.cancel();
        self.points.clearRetainingCapacity();
        if (!self.active()) return;
        if (@hasField(host.Session, "gestures")) {
            const arg = self.bound.?;
            if (arg.actor.len == 0) {
                arg.session.gestures.cancelLocal(.{ .space = arg.space, .observer = arg.observer, .view_id = arg.view_id });
            } else {
                arg.session.gestures.cancelClient(.{
                    .space = arg.space,
                    .observer = arg.observer,
                    .view_id = arg.view_id,
                    .shared = arg.shared,
                    .client = if (arg.shared) "" else arg.actor,
                }, arg.actor);
            }
            self.clearDraft();
            self.invalidate();
            return;
        }
        self.cancelPressed() catch |err| {
            self.clearDraft();
            self.invalidate();
            switch (err) {
                // A rejected submission or a removed composition already
                // released the stroke and its observation in the session.
                error.NoGesture, error.InvalidObservation, error.MissingSpace => {},
                else => std.log.warn("取消画布手势失败 {s}", .{@errorName(err)}),
            }
        };
    }

    fn clearDraft(self: *Canvas) void {
        self.released = false;
        self.last = null;
        self.stamp = 0;
        self.values = null;
        _ = self.draft.reset(.free_all);
    }

    pub fn view(self: *Canvas, a: j.A, args: Args, settings: ?j.V) !j.V {
        if (args.editor == null) return error.MissingEditor;
        var data = try args.target(a);
        if (settings) |v| {
            self.cancel();
            try data.object.put(a, "settings", v);
        }
        var detail: ?j.S = null;
        const result = try args.session.call(a, "view", data, &detail);
        if (settings != null) self.invalidate();
        return result;
    }

    /// Borrow only while holding the session gate. A new target or revision
    /// goes through view() to restore defaults and repair stale selections.
    /// A peer's active stroke keeps ownership during an attach or a redraw.
    pub fn readSettings(self: *Canvas, a: j.A, args: Args) !j.V {
        const editor = args.editor orelse return error.MissingEditor;
        const saved = if (args.shared)
            try args.session.gestures.boundSettings(a, args.session, args.space, args.observer, args.view_id, args.id, editor)
        else
            null;
        if (saved) |settings| {
            if (self.bound) |bound| if (bound.sameTarget(args) and bound.revision == args.revision) return settings;
        }
        const reply = self.view(a, args, null) catch |err| switch (err) {
            error.GestureInProgress, error.ViewBusy => return saved orelse return err,
            else => return err,
        };
        return j.field(reply, "settings");
    }

    fn dropOffer(self: *Canvas) void {
        if (self.offer) |offer| offer.image.release();
        self.offer = null;
    }

    fn drawing(self: *Canvas) ?host.media.Image {
        return if (self.offer) |offer| offer.image else self.picture;
    }

    fn clearImage(self: *Canvas) void {
        if (self.picture) |image| image.release();
        self.picture = null;
        if (self.directory != null or self.sampled != null or self.plot != null) _ = self.target_arena.reset(.retain_capacity);
        self.sampled = null;
        self.plot = null;
        self.directory = null;
        self.drawn = null;
        self.width = 0;
        self.height = 0;
        self.published_mark = 0;
    }

    /// Consume a prepared image. Display and observation reference the same
    /// original even if the caller closes its own lease immediately.
    fn adopt(self: *Canvas, image: host.media.Image, args: Args, revision: i64, t: f64) void {
        self.clearImage();
        self.picture = image;
        self.width = image.width;
        self.height = image.height;
        const bound = &self.bound.?;
        bound.revision = revision;
        bound.t = t;
        bound.scale = args.scale;
        bound.seek_serial = args.seek_serial;
        self.dirty = false;
    }

    /// The editing position is not a projection request. Compare it with
    /// this canvas's own capture only when the named view advances.
    pub fn checkPosition(self: *Canvas, generation: u64, position: j.V, playing: bool) void {
        if (self.generation == generation or self.active()) return;
        self.generation = generation;
        if (!self.dirty and self.sampled != null and host.merge.equal(j.get(self.sampled.?, "position") orelse j.empty, position)) return;
        if (!playing) self.paint.cancel();
        self.invalidate();
    }

    /// All placements follow the same contract. A position is shared by the
    /// view. The editor generation tracks just its settings, selection,
    /// referenced instances and peer drafts. Do not cancel our own stroke.
    fn checkView(self: *Canvas, args: Args) void {
        const editor = args.editor orelse return;
        if (!args.shared or self.active()) return;
        if (args.session.views.get(args.space, args.observer, args.view_id)) |record|
            self.checkPosition(record.generation, record.position, args.playing);
        const generation = args.session.gestures.editorGeneration(args.space, args.observer, args.view_id, args.id, editor);
        if (generation != self.settings_generation) {
            self.paint.cancel();
            self.invalidate();
            self.settings_generation = generation;
        }
    }

    pub fn timed(spec: j.V) bool {
        const schema = j.get(spec, "request") orelse return false;
        return j.get(j.get(schema, "fields") orelse return false, "t") != null;
    }

    pub fn timedTarget(a: j.A, session: *host.Session, space: j.S, id: i64) !bool {
        const modules = session.modulesOf(space);
        const snapshot = (session.borrow(space) orelse return error.MissingSpace).value;
        const comp = try j.comp(a, snapshot, id);
        const manifest = modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
        return timed(modules.format(try j.str(manifest, "projection")) orelse return error.MissingFormat);
    }

    fn observe(self: *Canvas, c: *ui.Context, args: Args, w: u32, h: u32) !void {
        const a = c.alloc();
        var data = try args.target(a);
        try data.object.put(a, "request", try args.sampleRequest(a, w, h));
        if (args.editor != null) {
            try data.object.put(a, "appearance", j.string(if (args.dark) "dark" else "light"));
        }
        if (!self.active()) try data.object.put(a, "revision", j.int(args.revision));
        self.dirty = true;
        const mode: host.demand.Mode = if (self.active()) .exact else if (args.playing) .continuous else .latest;
        const done = try self.paint.observe(c, args.session, data, mode, args.seek_serial) orelse return;
        defer done.release();
        const result = done.result catch |err| {
            self.note(done.detail orelse "");
            return err;
        };
        const req = try j.field(done.args, "request");
        const t = if (j.get(req, "t")) |v| v.float else 0;
        const image = done.raw.image orelse return error.ExpectedImage;
        if (image.width != w or image.height != h or
            (image.texture == null and image.display().len != @as(usize, w) * h * 4))
            return error.InvalidImageSize;
        const interactive = args.editor != null and (j.get(result, "pointer") orelse j.V{ .bool = false }).bool;
        const next = if (interactive) try j.id(try j.field(result, "observation")) else null;
        if (self.active() and self.observation != next) return error.ObservationChanged;
        self.observation = next;
        const shown = j.get(result, "checkedRevision") orelse j.get(result, "revision") orelse j.int(args.revision);
        self.adopt(image.retain(), args, if (self.active()) shown.integer else args.revision, t);
        // Position belongs to this drawing. Never read a later live view when
        // someone asks to retain the already presented frame.
        if (args.editor != null) self.sampled = try j.clone(self.target_arena.allocator(), j.get(result, "request") orelse req);
        if (j.get(result, "plot")) |plot| self.plot = try j.clone(self.target_arena.allocator(), plot);
        if (done.directory) |directory| {
            var storage = try self.target_arena.allocator().alloc(u8, directory.size());
            self.directory = directory.copyTo(&storage);
        }
    }

    /// NanoUI can rebuild several times in one frame. The final CPU frame
    /// identifies the texture selected for drawing, never a speculative
    /// pass. The image stays leased until the next draw or view teardown.
    pub fn presented(self: *Canvas, c: *ui.Context) void {
        const drawn = self.drawn orelse return;
        self.drawn = null;
        if (self.offer == null and (self.dirty or self.watch_mark == 0 or self.published_mark == self.watch_mark)) return;
        if (drawn.frame != c.frame or drawn.slot >= c.textures.items.len) return;
        const image = self.drawing() orelse return;
        const selected = c.textures.items[drawn.slot];
        const expected = observe_ui.texture(image);
        if (selected.mtl_texture != expected.mtl_texture or
            (selected.mtl_texture == null and selected.bgra.ptr != expected.bgra.ptr)) return;
        for (c.hits.items) |hit| {
            if (hit.id == drawn.node and hit.rect.w > 0 and hit.rect.h > 0) break;
        } else return;
        if (has_stream) if (self.offer) |offer| {
            self.offer = null;
            var source = self.bound.?;
            source.scale = offer.scale;
            source.seek_serial = offer.seek_serial;
            self.adopt(offer.image, source, offer.revision, offer.t);
            self.frames.presented();
        };
        if (!has_frames or self.dirty or self.watch_mark == 0 or self.published_mark == self.watch_mark) return;
        const b = self.bound.?;
        self.published_mark = self.watch_mark;
        _ = b.session.frames.desktop(c.alloc(), b.space, b.observer, b.view_id, b.id, b.revision, self.sampled orelse (b.sampleRequest(c.alloc(), image.width, image.height) catch return), image, .{
            .watch = self.watch_mark,
            .editor = b.editor orelse "",
            .player = b.player orelse "",
            .appearance = if (b.editor == null) "" else if (b.dark) "dark" else "light",
            .directory = self.directory,
            .plot = self.plot,
            .surface = b.surface orelse if (b.shared) "image/stage" else "",
        }) catch return; // Retention pressure must not interrupt presentation.
    }

    fn pointerArgs(self: *Canvas, a: j.A, phase: Phase, point: ?Sample) !j.V {
        const args = self.bound.?;
        var data = try j.obj(a, .{
            .space = j.string(args.space),
            .observer = j.string(args.observer),
            .viewId = j.string(args.view_id),
            .observation = j.int(self.observation.?),
            .phase = j.string(@tagName(phase)),
        });
        if (args.preview_fields and (phase == .down or phase == .drag))
            try data.object.put(a, "includeValues", .{ .bool = true });
        if (args.actor.len != 0) try data.object.put(a, "_client", j.string(args.actor));
        if (point) |p| {
            try data.object.put(a, "x", .{ .float = p.x });
            try data.object.put(a, "y", .{ .float = p.y });
            try data.object.put(a, "pressure", .{ .float = p.pressure });
        }
        return data;
    }

    fn cancelPressed(self: *Canvas) !void {
        var arena = Arena.init(backing);
        defer arena.deinit();
        const a = arena.allocator();
        var detail: ?j.S = null;
        _ = try self.bound.?.session.call(a, "pointer", try self.pointerArgs(a, .cancel, null), &detail);
        self.clearDraft();
        self.invalidate();
    }

    fn pointer(self: *Canvas, phase: Phase, point: Sample) !void {
        // An event supersedes only a repaint. Keep stroke samples in order;
        // never run a drag against an uncommitted down or a different token.
        if (self.points.items.len >= 1024) return error.GestureQueueFull;
        self.paint.cancel();
        try self.points.append(backing, .{ .phase = phase, .point = point });
        self.last = point;
        self.released = phase == .up;
        self.invalidate();
    }

    fn advance(self: *Canvas, c: *ui.Context) !void {
        while (self.points.items.len != 0) {
            const first = self.points.items[0];
            if (self.pointer_work.task == null) {
                const data = try self.pointerArgs(c.alloc(), first.phase, first.point);
                try self.pointer_work.submit(self.bound.?.session, "pointer", data, false);
            }
            const done = self.pointer_work.poll(c) orelse return;
            defer done.release();
            const response = done.result catch |err| {
                self.note(done.detail orelse "");
                return err;
            };
            _ = self.points.orderedRemove(0);
            c.changed = true;
            if (first.phase == .up) {
                self.committed = true;
                self.observation = null;
                return self.clearDraft();
            }
            _ = self.draft.reset(.retain_capacity);
            self.values = if (self.bound.?.preview_fields)
                try j.clone(self.draft.allocator(), try j.field(response, "values"))
            else
                null;
            self.stamp +%= 1;
        }
    }

    // NanoUI records the full layout rectangle and the visible hit region
    // separately. A scroll clip changes the latter, never the image origin.
    fn sample(self: *const Canvas, c: *ui.Context, id: u64, rect: ui.Rect) ?Sample {
        const p = c.input.mouse;
        const image = rect.snapped(c.scale);
        if (!image.contains(p)) return null;
        for (c.hits.items) |hit| {
            if (hit.id == id and hit.rect.contains(p)) break;
        } else return null;
        const transform = ImagePlacement.init(image, self.width, self.height);
        return .{
            .x = transform.sourceX(p.x),
            .y = transform.sourceY(p.y),
            .pressure = if (c.input.pen) |pen| pen.pressure else 1,
        };
    }

    fn interact(self: *Canvas, c: *ui.Context, it: ui.Interaction, container_id: u64, rect: ui.Rect) !void {
        const input = &c.input;
        if (!c.window_focused or !input.window_active or input.pointer_cancelled or
            (self.active() and (c.active != it.id or (!input.down and !input.released) or
                input.key == .escape or c.shortcut(.{ .key = ui.Shortcut.escape }))))
        {
            if (self.active()) {
                self.cancel();
                c.changed = true;
            }
            return;
        }
        if (it.hovered or self.active()) c.cursor = .crosshair;
        if (!self.active() and !(it.pressed and input.pressed)) return;
        // A new press belongs to what was last drawn. Once captured, a
        // drag follows the resized content immediately. Clip it to the
        // current scroll viewport, not to last frame's child extent.
        const here = if (self.active()) self.sample(c, container_id, rect) else self.sample(c, it.id, it.rect orelse rect);
        if (self.last) |last| {
            if (input.released) {
                try self.pointer(.up, here orelse last);
            } else {
                const p = here orelse return;
                if (std.meta.eql(p, last)) return;
                try self.pointer(.drag, p);
            }
        } else {
            try self.pointer(.down, here orelse return);
        }
        c.changed = true;
    }

    pub fn fit(area: ui.Rect, aspect: f32) ui.Rect {
        if (aspect <= 0 or area.w <= 0 or area.h <= 0) return area;
        const w = @min(area.w, area.h * aspect);
        const h = @min(area.h, area.w / aspect);
        return .{ .x = area.x + (area.w - w) * 0.5, .y = area.y + (area.h - h) * 0.5, .w = w, .h = h };
    }

    /// Fill the caller's rectangle. Keep one Canvas per (observer, viewId)
    /// and call deinit before releasing its Session.
    pub fn show(self: *Canvas, c: *ui.Context, given: Args) !void {
        self.committed = false;
        self.monitor = null;
        self.dropOffer();
        self.drawn = null;
        var args = given;
        args.uses_time = if (@hasDecl(host.Session, "modulesOf")) try timedTarget(c.alloc(), args.session, args.space, args.id) else true;
        if (!args.uses_time) {
            args.t = 0;
            args.playing = false;
        }
        args.scale = c.scale;
        args.dark = c.theme.dark;
        const box = ui.div(c).sizeFull().clip();
        defer box.end();
        c.node(box.index).layout_dependent = true;
        const surface_id: ?j.S = args.surface orelse if (args.shared) @as(?j.S, "image/stage") else null;
        ui.access.describe(c, box.index, .{
            .role = .group,
            .label = "画布容器",
            .target = if (surface_id) |name| .{ .id = c.print("bounds/{s}", .{name}), .scope = "canvas", .action = "bounds" } else null,
        });
        errdefer {
            // A rejected release must drop the draft before this frame is
            // painted. Otherwise it could stay visible until the next input.
            if (self.active()) c.changed = true;
            self.cancel();
            self.invalidate();
        }
        if (self.bound == null or self.bound.?.uses_time != args.uses_time or !self.bound.?.sameTarget(args)) {
            self.cancel();
            self.bound = null;
            self.observation = null;
            self.clearImage();
            _ = self.names.reset(.retain_capacity);
            if (args.editor != null) _ = try self.readSettings(c.alloc(), args);
            self.bound = try args.snapshot(self.names.allocator());
            self.invalidate();
        }
        self.checkView(args);
        if (args.editor != null and self.bound.?.dark != args.dark) {
            self.bound.?.dark = args.dark;
            self.paint.cancel();
            self.invalidate();
        }
        // Subscribing takes a lease on the next visible image, including a
        // still frame. It never resets a decoder or changes sample identity.
        if (has_frames) self.watch_mark = args.session.frames.watchMark(args.space);
        const container = c.interact(box.index, .{});
        const bounds = container.rect orelse {
            self.cancel();
            return;
        };
        const rect = (try self.placement.get(args.session, c.alloc(), bounds, args.aspect)).snapped(c.scale);
        if (rect.w <= 0 or rect.h <= 0) {
            self.cancel();
            return;
        }
        // Textures, accessibility targets and hit tests share the exact
        // same positioned node. A clip affects visibility, never the origin.
        const content = ui.div(c).absolute().offset(rect.x - bounds.x, rect.y - bounds.y).size(rect.w, rect.h).control();
        defer content.end();
        // Unannotated editors can align a ruler to the full image. Only a
        // published plot supplies a numeric transform for automation.
        if (args.editor != null) self.monitor = .{ .x = rect.x, .y = rect.y, .w = rect.w, .h = rect.h, .mapping = .linear };
        var placed: ?ui.access.Plot = null;
        defer ui.access.describe(c, content.index, .{
            .role = .image,
            .label = args.editor orelse "投影",
            .target = if (surface_id) |name| .{ .id = name, .scope = "inspector", .action = "editSurface", .plot = if (placed) |*p| p else null } else null,
        });
        const it = c.interact(content.index, .{});
        // A press refers to the previously painted observation, even if a
        // resize or a concurrent revision is also due in this frame.
        if (self.observation != null and !self.released and (!self.dirty or self.active())) try self.interact(c, it, container.id, rect);
        try self.advance(c);
        if (self.active()) {
            if (self.dirty and self.pointer_work.task == null) try self.observe(c, self.bound.?, self.width, self.height);
        } else {
            const pixels = rect.devicePixels(c.scale);
            const w: u32 = @intFromFloat(pixels.w);
            const h: u32 = @intFromFloat(pixels.h);
            // Cold still images and editor views keep the normal shared
            // observation path. Once playback starts, keep its private
            // decoder and bounded frame cache alive across pauses.
            if (has_stream and args.uses_time and args.editor == null and (args.playing or
                (args.session.gate != null and self.frames.last != null)))
            {
                const bound = &self.bound.?;
                const had_frame = self.frames.displayed != null;
                if (self.frames.worker == null) self.frames.config = host.frame_stream.Config.desktop();
                var interval: f64 = 0;
                if (self.frames.last) |last| {
                    interval = last.step;
                    if (args.playing and last.mode == .playing and last.seek_serial == args.seek_serial) {
                        const dt = args.t - last.t;
                        if (dt != 0 and @abs(dt) <= 0.25) interval = dt;
                    }
                }
                var input: host.frame_stream.Input = .{
                    .id = args.id,
                    .t = args.t,
                    .width = w,
                    .height = h,
                    .image_only = args.image_only,
                    .seek_serial = args.seek_serial,
                    .mode = if (args.playing) .playing else .paused,
                    .live_clock = args.playing,
                    .step = if (!args.playing and interval == 0) 1.0 / 30.0 else interval,
                };
                if (try args.cadence()) |ordered| {
                    input.t = ordered.t;
                    input.next_t = ordered.next_t;
                    input.step = ordered.step;
                }
                self.paint.cancel();
                const frame = try self.frames.update(c.alloc(), args.session, args.space, args.player, input, bgra);
                if (frame) |delivery| {
                    self.offer = .{
                        .image = delivery.image,
                        .revision = delivery.revision,
                        .t = delivery.t,
                        .scale = args.scale,
                        .seek_serial = args.seek_serial,
                    };
                } else if (self.frames.displayed != null) {
                    // The presentation's reads still match this revision.
                    bound.revision = args.revision;
                } else if (had_frame or self.dirty or self.width != w or self.height != h or
                    bound.revision != args.revision or bound.seek_serial != args.seek_serial or args.t < bound.t)
                {
                    self.clearImage();
                }
                if (self.drawing() == null) {
                    c.animationFrame();
                    return;
                }
            } else {
                if (has_stream) self.frames.cancel();
                self.why_len = 0;
                if (self.dirty or self.width != w or self.height != h or
                    self.bound.?.revision != args.revision or self.bound.?.t != args.t or
                    self.bound.?.scale != args.scale or self.bound.?.seek_serial != args.seek_serial)
                    try self.observe(c, args, w, h);
            }
        }
        const image = self.drawing() orelse return;
        if (self.plot) |plot| {
            placed = ImagePlacement.init(rect, image.width, image.height).window(plot);
            self.monitor = placed;
        }
        self.drawn = .{ .frame = c.frame + 1, .slot = c.textures.items.len, .node = it.id };
        ui.texture(c, .{
            .width = .fill,
            .height = .fill,
        }, observe_ui.texture(image), .{ 0, 0, 1, 1 }, 1);
    }
};
