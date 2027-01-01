//! The only durable changes here are Session requests. NanoUI owns each
//! frame, Panel owns the active gesture, Editor owns one observer's selection.
const std = @import("std");
const host = @import("session");
const Layout = @import("workspace/layout.zig").Layout;
const j = host.j;
const nui = @import("nanoui");
const ui = nui.ui;
const inspector = @import("inspector");
const ctl = @import("controls.zig");
const theme = inspector.theme;
const Readout = @import("workspace/readout.zig").Readout;
const observation = @import("observation.zig");
const canvas = @import("inspector/inspector_canvas.zig");
const Picker = @import("inspector/inspector_picker.zig").Picker;
const settings = @import("inspector/inspector_settings.zig");
const errors = @import("errors.zig");
const Arena = std.heap.ArenaAllocator;
const backing = std.heap.page_allocator;
var serial = std.atomic.Value(u64).init(0);

const front = @import("frontends.zig");
pub const Editor = struct {
    form: front.Form = .{},
    workspace_generation: u64 = 0,
    mount: ?Mount = null,
    metrics: ?Metrics = null,
    layout_override: ?j.V = null,
    dialogs: ?*@import("dialogs.zig").Dialogs = null,
    session: *host.Session,
    space: j.S,
    id: i64,
    key: j.S,
    t: f64 = 0,
    observer: j.S,
    owner: Arena,
    picker: Picker = .{},
    views: canvas.Views = .{},
    panel: inspector.Panel = inspector.Panel.init(backing),
    selection: settings.Selection = .{},
    view_settings: settings.Settings = .{},
    failure: ?anyerror = null,
    message: @import("diagnostic.zig").Notice = .{},
    preview: bool = false,
    canvas_preview: bool = false,
    queued: bool = false,
    /// Inside the workspace its own bars already name the environment, the
    /// saved state and the composition.
    embedded: bool = false,
    shared: ?@import("workspace/desk_views.zig").Address = null,
    /// Set by a reference's source button and taken by the workspace.
    follow: ?inspector.Source = null,
    /// The same for an editor's "edit on stage" button.
    enlarge: [260]u8 = undefined,
    enlarge_len: usize = 0,
    staged: j.S = "",
    focused_stage: bool = false,
    observed_at: ?i64 = null,
    observed_time: f64 = 0,
    presentation: j.S = "value",
    saved: Readout = .{},
    overlay: Readout = .{},
    submission: observation.Lane = .{},
    submitted: inspector.Panel = inspector.Panel.init(backing),
    overlay_stamp: u64 = 0,
    controls_arena: Arena = .init(backing),
    controls: []const Control = &.{},

    const Mount = struct { index: u32, id: u64, generation: u64, window: ui.Size };
    const margin = 12;
    const status_height = 34;
    const result_height = 42;
    const Metrics = struct {
        width: f32,
        height: f32,
        visibleWidth: f32,
        visibleHeight: f32,
        panelWidth: f32,
        panelHeight: f32,
        minWidth: f32,
        minHeight: f32,
        overflowX: f32,
        overflowY: f32,
        scrollY: f32,
        scrollMaxY: f32,
    };

    fn hasResult(self: *const Editor) bool {
        return j.eq(self.presentation, "value") or (self.preview and self.overlay.failure);
    }

    // Capture only the final frame. Layout can rebuild several times before
    // NanoUI has assigned rectangles, including when the GUI changes routes.
    pub fn measure(self: *Editor, c: *ui.Context) void {
        const mount = self.mount orelse return;
        if (mount.index >= c.nodes.items.len or c.node(mount.index).id != mount.id) {
            self.mount = null;
            self.metrics = null;
            return;
        }
        const root = c.node(mount.index);
        var clip = root.rect;
        var parent = root.parent;
        while (parent < c.nodes.items.len) {
            const node = c.node(parent);
            if (node.style.clip or node.style.scroll or node.style.scroll_x or parent == 0)
                clip = clip.intersect(node.rect);
            parent = node.parent;
        }
        const extra: f32 = margin + status_height + @as(f32, if (self.hasResult()) result_height else 0);
        const w = @max(0, clip.w - 2 * margin);
        const h = @max(0, clip.h - extra);
        const min_w = 2 * margin + inspector.minWidth;
        const min_h = extra + inspector.minHeight(w);
        const scroll_id = self.panel.body_scroll;
        if (self.metrics == null or self.metrics.?.panelWidth != w or self.metrics.?.panelHeight != h)
            c.frameIn(0);
        self.metrics = .{
            .width = root.rect.w,
            .height = root.rect.h,
            .visibleWidth = clip.w,
            .visibleHeight = clip.h,
            .panelWidth = w,
            .panelHeight = h,
            .minWidth = min_w,
            .minHeight = min_h,
            .overflowX = @max(0, @max(root.rect.w, min_w) - clip.w),
            .overflowY = @max(0, @max(root.rect.h, min_h) - clip.h),
            .scrollY = if (scroll_id) |id| ui.scrollOffset(c, id, .y) else 0,
            .scrollMaxY = if (scroll_id) |id| c.scroll_max.get(id) orelse 0 else 0,
        };
    }

    const Control = struct { label: j.S, value: j.S, selected: bool, x: f32, y: f32, width: f32, height: f32 };

    pub fn init(session: *host.Session, space: j.S, id: i64) !Editor {
        var tmp = Arena.init(backing);
        defer tmp.deinit();
        const a = tmp.allocator();
        var detail: ?j.S = null;
        const state = try session.call(a, "state", try j.obj(a, .{ .space = j.string(space) }), &detail);
        _ = try j.comp(a, state, id);
        var owner = Arena.init(backing);
        errdefer owner.deinit();
        const long = owner.allocator();
        // Every window gets a separate observer, even for the same space/id.
        return .{
            .session = session,
            .space = try long.dupe(u8, space),
            .id = id,
            .key = try j.key(long, id),
            .observer = try long.print("desktop-{d}", .{serial.fetchAdd(1, .monotonic)}),
            .owner = owner,
        };
    }

    pub fn cancel(self: *Editor) void {
        self.panel.cancel();
        self.overlay.work.cancel();
        self.saved.close();
        self.observed_at = null;
        self.overlay_stamp = 0;
        self.views.cancel();
        self.picker.opened = false;
        self.preview = false;
        self.canvas_preview = false;
        self.queued = false;
        self.failure = null;
        self.message.clear();
    }

    /// Retain this inspector's observer, selected keys and layout while away.
    /// The next frame rebuilds its controls from the live composition.
    pub fn suspendForSource(self: *Editor) void {
        self.cancel();
        self.session.gestures.cancelObserver(self.space, self.observer);
        self.views.deinit();
        _ = self.panel.arena.reset(.free_all);
        _ = self.panel.arguments.reset(.free_all);
        _ = self.controls_arena.reset(.free_all);
        self.controls = &.{};
        self.staged = "";
        self.presentation = "value";
        self.observed_at = null;
        self.follow = null;
    }

    /// Only the public catalog can name an initial inspector row. Never
    /// guess the first row or mutate a dedicated editor's private settings.
    pub fn selectMember(self: *Editor, result: j.V) !void {
        if (j.get(result, "member") == null) return;
        self.panel.initial_selection_handled = true;
        const path = j.str(result, "selectionPath") catch return;
        const slash = std.mem.findScalarLast(u8, path, '/') orelse return error.InvalidPath;
        if (slash == 0 or slash + 2 >= path.len or path[slash + 1] != '@') return error.InvalidPath;
        try self.selection.set(.{ .path = path[0..slash], .keys = &.{path[slash + 2 ..]} });
        self.views.initial_selection = try self.owner.allocator().dupe(u8, path);
        self.panel.reveal_selection = true;
    }

    pub fn deinit(self: *Editor) void {
        self.message.deinit();
        self.form.deinit();
        self.overlay.work.cancel();
        self.saved.close();
        self.submission.cancel();
        self.submitted.deinit();
        self.views.deinit();
        self.session.gestures.dropObserver(self.space, self.observer);
        self.picker.deinit();
        self.panel.deinit();
        self.selection.deinit();
        self.view_settings.reset();
        self.controls_arena.deinit();
        self.owner.deinit();
    }

    fn request(self: *Editor, a: j.A, op: j.S, args: anytype) !j.V {
        var detail: ?j.S = null;
        var data = try j.obj(a, args);
        try data.object.put(a, "space", j.string(self.space));
        return self.session.call(a, op, data, &detail) catch |err| {
            const reason = switch (err) {
                error.RebindRequired => "上级或来源已变，请重新选择子项",
                error.RequiredSelection => "必选项不能为空，请一起指定上级和子项",
                error.DanglingLocal => "目标对象不在当前列表中，请重新选择",
                error.DanglingMember => "当前来源中没有这个成员，请重新选择",
                error.DisconnectedMember => "请先选择来源，再选择成员",
                else => errors.describe(err),
            };
            self.message.print("{s} {s}", .{ reason, detail orelse "" });
            return err;
        };
    }

    fn sample(self: *Editor, a: j.A) !j.V {
        return if (try @import("canvas.zig").Canvas.timedTarget(a, self.session, self.space, self.id))
            j.obj(a, .{ .t = j.V{ .float = self.t } })
        else
            j.empty;
    }

    fn project(self: *Editor, c: *ui.Context, revision: j.V, change: ?inspector.Change, view_id: ?canvas.Active) !void {
        const target = if (change != null or view_id != null) &self.overlay else &self.saved;
        // The media player owns image/audio sampling. Don't render and encode
        // another frame merely to decorate the inspector's status line.
        if (!j.eq(self.presentation, "value")) {
            const label: j.S = if (j.eq(self.presentation, "image"))
                "图像"
            else if (j.eq(self.presentation, "audio"))
                "音频"
            else if (j.eq(self.presentation, "av"))
                "音画"
            else
                "使用播放器查看";
            target.show(j.string(label));
            return;
        }
        var tmp = Arena.init(backing);
        defer tmp.deinit();
        const a = tmp.allocator();
        const request_time = try self.sample(a);
        var args = if (change) |edit|
            try j.obj(a, .{
                .revision = j.int(@intCast(edit.revision)),
                .id = j.int(self.id),
                .request = request_time,
                .patches = edit.patches,
            })
        else if (view_id) |v|
            try j.obj(a, .{
                .id = j.int(self.id),
                .observer = j.string(v.observer),
                .viewId = j.string(v.view_id),
                .preview = j.V{ .bool = true },
                .request = request_time,
            })
        else
            try j.obj(a, .{ .revision = revision, .id = j.int(self.id), .request = request_time });
        try args.object.put(a, "space", j.string(self.space));
        try target.request(c, self.session, if (change == null) "observe" else "preview", args);
    }

    // Submitted text and action arguments can outlive the frame in which the
    // control emitted its intent. Retain only their storage until the verdict.
    fn exchangeInput(self: *Editor) void {
        inline for (.{ "arena", "arguments", "input", "output_path", "just_submitted", "submitted_draft" }) |key| {
            std.mem.swap(@FieldType(inspector.Panel, key), &@field(self.panel, key), &@field(self.submitted, key));
        }
    }

    fn complete(self: *Editor, c: *ui.Context) !void {
        const receipt = self.submission.poll(c) orelse return;
        defer receipt.release();
        defer {
            self.submitted.deinit();
            self.submitted = inspector.Panel.init(backing);
        }
        c.changed = true;
        _ = receipt.result catch |err| {
            self.message.print("{s} {s}", .{ errors.describe(err), receipt.detail orelse "" });
            if (!self.panel.editing()) self.exchangeInput();
            return err;
        };
        if (j.eq(receipt.op, "job.start")) self.queued = true;
        self.failure = null;
        self.message.clear();
    }

    fn submit(self: *Editor, c: *ui.Context, op: j.S, input: anytype) !void {
        try self.submitArgs(c, op, try j.obj(c.alloc(), input));
    }

    fn submitArgs(self: *Editor, c: *ui.Context, op: j.S, args: j.V) !void {
        if (self.submission.task != null) return error.EditPending;
        var scoped = args;
        try scoped.object.put(c.alloc(), "space", j.string(self.space));
        try self.submission.submit(self.session, op, scoped, false);
        self.exchangeInput();
        try self.complete(c);
    }

    fn handle(self: *Editor, c: *ui.Context, revision: j.V, manifest: j.V, event: inspector.Event) !void {
        if (event == .none) return;
        self.queued = false;
        var arena = Arena.init(backing);
        defer arena.deinit();
        const a = arena.allocator();
        switch (event) {
            .none => unreachable,
            .preview => |change| {
                // Each gesture sample replaces the previous preview. A plugin
                // may reject one sample and accept the next, so keep dragging.
                self.preview = true;
                self.project(c, revision, change, null) catch |err| self.overlay.failed(err);
                return;
            },
            .open => |source| self.follow = source,
            .stage => |name| if (name.len <= self.enlarge.len) {
                @memcpy(self.enlarge[0..name.len], name);
                self.enlarge_len = name.len;
            },
            .import => |job| {
                const field = job.field;
                const path = job.path orelse blk: {
                    if (self.dialogs) |dialogs| return dialogs.asset(field, job.revision);
                    // Standalone inspector, no Studio or attached sessions.
                    const paths = try nui.dialog.open(a, .{ .title = "选择要导入的素材", .button = "导入" }) orelse return;
                    if (paths.len == 0) return;
                    break :blk paths[0];
                };
                // The file becomes an ordinary asset first. Connecting it is a
                // second revision, so undo can also keep the file and only
                // disconnect it.
                const added = try self.request(a, "asset.import", .{ .path = j.string(path) });
                try self.submit(c, "patch", .{
                    .revision = try j.field(added, "revision"),
                    .id = j.int(self.id),
                    .patches = try field.patches(a, .{ .absolute = try j.field(added, "id") }),
                });
            },
            .action => |action| {
                const spec = try j.field(try j.field(manifest, "actions"), action.name);
                const background = (j.get(spec, "background") orelse j.V{ .bool = false }).bool;
                const payload = .{
                    .id = j.int(self.id),
                    .revision = j.int(@intCast(action.revision)),
                    .name = j.string(action.name),
                    .args = action.args,
                    .request = try self.sample(a),
                };
                if (action.output) |path| {
                    var job = try j.obj(c.alloc(), payload);
                    const output = if (path.len != 0) path else blk: {
                        const options = nui.dialog.SaveOptions{
                            .title = "导出到新目录",
                            .button = "导出",
                            .message = "请填写新文件夹名称。已有目录不会被覆盖。",
                            .name = "导出",
                        };
                        if (self.dialogs) |dialogs| return dialogs.exportJob(job, action.fixed, options);
                        break :blk try nui.dialog.save(a, options) orelse return;
                    };
                    try job.object.put(c.alloc(), "output", j.string(output));
                    try self.submitArgs(c, "job.start", job);
                } else if (background) {
                    _ = try self.request(a, "job.start", payload);
                    self.queued = true;
                } else try self.submit(c, "action", payload);
            },
            .cancel => {},
            .select => |selection| {
                try self.selection.set(selection);
                self.views.initial_selection = null;
            },
            .commit => |change| {
                try self.submit(c, "patch", .{
                    .revision = j.int(@intCast(change.revision)),
                    .id = j.int(self.id),
                    .patches = change.patches,
                });
            },
            .undo, .redo => {
                self.cancel();
                _ = try self.request(a, @tagName(event), .{ .revision = revision });
            },
        }
        self.preview = false;
        self.failure = null;
        self.message.clear();
    }

    fn draw(self: *Editor, c: *ui.Context) !void {
        const ink = theme.palette(c);
        defer self.views.endFrame();
        try self.complete(c);
        self.overlay.collect(c);
        self.saved.collect(c);
        if (self.saved.checked) |rev| {
            self.observed_at = rev;
            self.saved.checked = null;
        }
        const state = try self.request(c.alloc(), "state", .{});
        var retained: ?Layout = null;
        defer if (retained) |*r| r.end();
        const revision = try j.field(state, "revision");
        const can_undo = (try j.field(state, "canUndo")).bool;
        const can_redo = (try j.field(state, "canRedo")).bool;
        const current = j.get(try j.field(state, "comps"), self.key);
        // Registry declarations are borrowed only until a package is removed.
        const manifest = if (current) |comp| blk: {
            const target = try j.str(comp, "plugin");
            if (self.picker.removed(self.session.modulesOf(self.space), target)) {
                self.cancel();
                self.view_settings.reset();
            }
            break :blk self.session.modulesOf(self.space).manifest(target) orelse return error.MissingPackage;
        } else j.empty;

        const Tools = struct {
            editor: *Editor,
            declared: bool,
            layout: *Layout,
            target: j.S,
            fn draw(ptr: *anyopaque, ctx: *ui.Context) anyerror!void {
                const t: *@This() = @ptrCast(@alignCast(ptr));
                const e = t.editor;
                e.picker.automatic = e.panel.automatic;
                if (!try e.picker.show(ctx, &t.layout.modules, t.target, t.declared)) return;
                t.layout.coordinate();
                defer t.layout.resumeLayout();
                e.cancel();
                e.view_settings.reset();
                e.panel.automatic = e.picker.automatic;
                ctx.changed = true;
            }
        };

        var event: inspector.Event = .none;
        // The previous frame's texture has an intrinsic pixel size. A fill
        // starts at zero so opening the settings can shrink the canvas.
        const area = ui.div(c).sizeFull().clip();
        defer area.end();
        if (current) |comp| {
            const format = self.session.modulesOf(self.space).format(try j.str(manifest, "projection")) orelse return error.MissingFormat;
            // With no transport declaration the format is opaque. Its
            // editor and player are still fully usable.
            const kind: j.S = j.str(format, "present") catch "opaque";
            self.presentation = for ([_]j.S{ "value", "audio", "image", "av" }) |name| {
                if (j.eq(kind, name)) break name;
            } else "opaque";
            if (self.saved.detail != null and !j.eq(self.presentation, "value")) self.saved.close();
            if (self.saved.work.task == null and (self.saved.stale or self.observed_at != revision.integer or self.observed_time != self.t)) {
                self.project(c, revision, null, null) catch |err| self.saved.failed(err);
                self.observed_at = revision.integer;
                self.observed_time = self.t;
            }
            const region = self.metrics orelse return;
            if (region.panelWidth <= 0 or region.panelHeight <= 0) return;
            retained = try Layout.begin(self.session, self.space, c.alloc());
            const scope = &retained.?;
            defer scope.coordinate();
            if (self.saved.detail) |page| return page.draw(c, region.panelWidth);
            const digest = scope.modules.digest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
            const recovering = self.form.problem().len != 0;
            const layout = self.form.get(self.session, c.alloc(), manifest, digest, self.layout_override, .{
                .width = region.panelWidth,
                .height = region.panelHeight,
                .dark = c.theme.dark,
            }) catch |err| {
                // There is no form to show. Give the diagnostic its whole
                // viewport so a long provider or field path is still legible.
                const detail = ui.div(c).sizeFull().p(8).scrollY();
                defer detail.end();
                self.panel.body_scroll = c.node(detail.index).id;
                var style = theme.tint(ink.detail, ink.error_text);
                style.wrap = true;
                style.truncate = .none;
                ui.text(c, self.form.problem(), style);
                return err;
            };
            if (recovering) {
                self.failure = null;
                self.message.clear();
            }
            var tools = Tools{ .editor = self, .declared = layout.node != null, .layout = scope, .target = try j.str(comp, "plugin") };
            var frame = canvas.Frame{
                .layout = scope,
                .views = &self.views,
                .selection = &self.selection,
                .owner = self.owner.allocator(),
                .session = self.session,
                .space = self.space,
                .id = self.id,
                .revision = revision.integer,
                .t = self.t,
                .observer = self.observer,
                .shared = self.shared,
            };
            var lookup = host.choices.Lookup{ .snapshot = state, .pinned = scope.pinned, .modules = &scope.modules, .id = self.id };
            const source = try settings.localSource(&lookup, manifest, comp);
            if (self.picker.standalone) |key| {
                const surface = theme.surface(ui.div(c).sizeFull().clip(), .panel, 9, null);
                defer surface.end();
                const title = theme.chrome(ui.div(c).row().wFull().h(44).itemsCenter().px(12).gap(8).rounded(8));
                const name = ui.div(c).row().itemsCenter().wFull().clip().gap(8).tooltip(key, .{});
                const title_text = Picker.title(&scope.modules, key);
                ui.text(c, title_text, ink.body);
                name.end();
                const declaration = Picker.spec(&scope.modules, key) orelse return error.MissingEditor;
                const schema = try host.viewBindings.expanded(c.alloc(), &scope.modules, declaration);
                const fields = j.get(schema, "fields") orelse j.empty;
                if (fields.object.count() != 0 and self.view_settings.toggle(c)) {
                    scope.coordinate();
                    defer scope.resumeLayout();
                    self.cancel();
                }
                try Tools.draw(&tools, c);
                if (theme.iconTarget(c, "arrow.uturn.backward", "撤销", can_undo, ctl.target("inspector", "undo"))) event = .undo;
                if (theme.iconTarget(c, "arrow.uturn.forward", "重做", can_redo, ctl.target("inspector", "redo"))) event = .redo;
                title.end();
                const binding = blk: {
                    const frame_box = ui.div(c).sizeFull().clip();
                    defer frame_box.end();
                    break :blk try frame.show(c, key);
                };
                if (self.view_settings.open) {
                    const height = region.panelHeight;
                    try self.view_settings.show(c, &self.panel, binding, schema, source, height);
                }
            } else event = self.panel.show(c, .{
                .id = self.key,
                .title = try j.str(comp, "title"),
                .schema = source.schema,
                .layout = layout.node,
                .region = .{ .w = region.panelWidth, .h = region.panelHeight },
                .bounded = layout.bounded,
                .segments = layout.segments,
                .actions = j.get(manifest, "actions"),
                .canvas = frame.slot(),
                .index = source.index,
                .connections = source.connections,
                .logic = (try self.views.previewValues(c.alloc())) orelse source.values,
                .revision = @intCast(revision.integer),
                .selection = self.selection.value,
                .can_undo = can_undo,
                .can_redo = can_redo,
                .tools = .{ .ptr = &tools, .draw = Tools.draw },
                .can_open = self.embedded,
                .staged = self.staged,
                .can_import = true,
            }) catch |err| switch (err) {
                error.MissingTarget => {
                    // An undo can remove a selected key. Clear the entire
                    // batch instead of silently editing a smaller set.
                    if (self.selection.value.keys.len == 0) return err;
                    self.selection.deinit();
                    self.views.initial_selection = null;
                    self.panel.reveal_selection = false;
                    self.preview = false;
                    c.changed = true;
                    return;
                },
                else => return err,
            };
            // A row click already has a visible target. A canvas pick may
            // name a row that the list has not even mounted yet.
            if (event == .select) self.panel.reveal_selection = false;
            if (event == .none) if (frame.picked) |picked| {
                event = .{ .select = picked };
                self.panel.reveal_selection = picked.keys.len == 1;
            };
            if (frame.active_view) |active| {
                self.queued = false;
                self.canvas_preview = true;
                self.preview = true;
                const stamp = self.views.previewStamp();
                if (stamp != 0 and (self.overlay.stale or stamp != self.overlay_stamp)) {
                    self.project(c, revision, null, active) catch |err| self.overlay.failed(err);
                    self.overlay_stamp = stamp;
                }
            } else if (self.canvas_preview) {
                self.overlay.work.cancel();
                self.overlay_stamp = 0;
                self.canvas_preview = false;
                self.preview = false;
            }
        } else {
            // Undoing creation removes this composition. Leave redo reachable.
            self.cancel();
            self.saved.len = 0;
            self.observed_at = null;
            const blank = ui.div(c).sizeFull().center().gap(12);
            ui.text(c, "当前修订中没有这份合成", ink.body);
            const controls = ui.div(c).row().gap(8);
            if (theme.iconTarget(c, "arrow.uturn.backward", "撤销", can_undo, ctl.target("inspector", "undo"))) event = .undo;
            if (theme.iconTarget(c, "arrow.uturn.forward", "重做", can_redo, ctl.target("inspector", "redo"))) event = .redo;
            controls.end();
            blank.end();
        }
        if (event == .none and !self.panel.editing() and !self.canvas_preview) {
            if (can_undo and c.shortcut(.{ .key = 'z', .cmd = true })) event = .undo;
            if (can_redo and c.shortcut(.{ .key = 'z', .cmd = true, .shift = true })) event = .redo;
        }
        if (event != .none) c.changed = true;
        try self.handle(c, revision, manifest, event);
    }

    pub fn view(self: *Editor, c: *ui.Context) void {
        const gate = if (!self.embedded) self.session.gate else null;
        if (gate) |g| g.lockUncancelable(self.session.io);
        defer if (gate) |g| {
            g.unlock(self.session.io);
            observation.afterView();
        };
        theme.adopt(c);
        // A standalone inspector hosts a single schema control directly.
        // It has no workspace route, tabs or application chrome.
        const ink = theme.palette(c);
        ui.key(c, self.observer);
        const outer = ui.div(c).sizeFull().clip().bg(ink.dark);
        defer outer.end();
        const node = c.node(outer.index);
        node.layout_dependent = true;
        const mount = Mount{ .index = outer.index, .id = node.id, .generation = self.workspace_generation, .window = c.size };
        if (self.mount == null or self.mount.?.id != mount.id or self.mount.?.generation != mount.generation or
            !std.meta.eql(self.mount.?.window, c.size))
        {
            self.metrics = null;
            c.frameIn(0);
        }
        self.mount = mount;
        self.panel.body_scroll = null;
        const page = ui.div(c).sizeFull().px(margin).pt(margin);
        defer page.end();
        if (self.metrics) |m| _ = page.size(m.visibleWidth, m.visibleHeight);
        const controls_start = c.a11y_items.items.len;
        self.panel.holdInput(self.failure != null and self.message.handling(c));
        self.draw(c) catch |err| {
            self.views.cancel();
            if (!self.panel.restoreInput()) self.panel.cancel();
            self.preview = false;
            self.canvas_preview = false;
            self.failure = err;
        };
        const failed = self.failure != null or (self.preview and self.overlay.failure);
        // Media already shows its result on the stage. Only a value has
        // something to read here, unless a preview needs to explain itself.
        if (self.hasResult()) {
            const result = self.readout();
            const bar = ui.div(c).wFull().h(result_height).pt(8);
            const display = theme.surface(ui.div(c).sizeFull(), .well, 7, null);
            _ = display.content.row().px(10).itemsCenter().gap(8).clip();
            const color = if (self.overlay.failure and self.preview) ink.error_text else if (self.preview) ink.selected else ink.accent;
            ui.text(c, if (self.preview) "预览" else "结果", ink.detail);
            const value = ui.div(c).w(0).grow().clip().tooltip(result, .{});
            ui.text(c, result, theme.tint(ink.number, color));
            value.end();
            if (self.saved.detail != null) {
                if (ctl.button(c, "收起", .{ .width = 50, .target = ctl.target("result", "close") })) {
                    self.saved.close();
                    self.observed_at = null;
                }
            } else if (j.eq(self.presentation, "value") and !self.preview) {
                if (ctl.button(c, "展开", .{ .width = 50, .enabled = !self.panel.hasDraft(), .target = ctl.target("result", "expand") })) {
                    self.saved.expand() catch |err| self.saved.failed(err);
                    self.observed_at = null;
                }
            }
            display.end();
            bar.end();
        }
        const foot = ui.div(c).row().wFull().h(status_height).itemsCenter().gap(12).clip();
        defer foot.end();
        if (self.failure) |failure| {
            ui.icon(c, "exclamationmark.triangle", .{ .size = 13, .color = ink.error_text });
            const issue = self.form.problem();
            const reason = if (self.message.text().len > 0) self.message.text() else errors.describe(failure);
            self.message.show(c, "inspector", if (issue.len > 0) "属性布局无效" else reason, if (issue.len > 0) issue else reason);
        } else if (self.saved.detail != null) {
            ui.text(c, "结果只读，收起后继续编辑", ink.detail);
        } else if (self.preview and !failed) {
            ctl.led(c, ink.selected);
            ui.text(c, "预览中，松手提交，Esc 取消", theme.tint(ink.detail, ink.selected));
        } else if (self.submission.task != null) {
            ctl.led(c, ink.accent);
            ui.text(c, "正在计算本次修改…", ink.detail);
        } else if (self.queued) {
            ctl.led(c, ink.accent);
            ui.text(c, "已交给后台，在「后台任务」里查看", theme.tint(ink.detail, ink.accent));
        } else if (self.view_settings.open) {
            ui.text(c, "视图参数只影响这个窗口", ink.detail);
        } else if (self.picker.standalone == null) {
            var has_rows = false;
            var has_fields = false;
            for (c.a11y_items.items[controls_start..]) |item| switch (item.role) {
                .row => has_rows = true,
                .slider => has_fields = true,
                else => {},
            };
            const width = if (c.rects.get(c.node(page.index).id)) |r| r.w else c.size.w;
            if (has_fields) ui.text(c, if (width > 330) "拖动调值，单击输入，Shift 微调" else "拖动调值，单击输入", ink.detail);
            if (has_rows and self.embedded and width > 330) {
                ui.spacer(c);
                ui.text(c, "Shift 单击多选", ink.detail);
            }
        }
        if (self.embedded or self.failure != null) return;
        ui.spacer(c);
        ui.text(c, @import("persistence.zig").label(c, self.session, self.space), theme.tint(ink.detail, ink.active_text));
    }

    fn readout(self: *const Editor) j.S {
        return if (self.preview) self.overlay.text() else if (self.saved.len > 0) self.saved.text() else "—";
    }

    // Hidden runs can target a control by its accessibility label even after
    // resizing or regrouping. Copy only the last frame's visible controls.
    pub fn afterFrame(ptr: *anyopaque, c: *ui.Context) void {
        const self: *Editor = @ptrCast(@alignCast(ptr));
        self.measure(c);
        _ = self.controls_arena.reset(.retain_capacity);
        const a = self.controls_arena.allocator();
        self.controls = &.{};
        const controls = a.alloc(Control, c.a11y_items.items.len) catch return;
        for (controls, c.a11y_items.items) |*control, item| {
            const r = c.nodes.items[item.node_index].rect;
            control.* = .{
                .label = a.dupe(u8, item.label) catch return,
                .value = if (item.password) "" else a.dupe(u8, item.value) catch return,
                .selected = item.selected,
                .x = r.x + r.w / 2,
                .y = r.y + r.h / 2,
                .width = r.w,
                .height = r.h,
            };
        }
        self.controls = controls;
    }

    // For hidden window runs, inspect the actual plugin after the last frame.
    pub fn report(self: *Editor, a: j.A, io: std.Io) !void {
        if (self.failure) |err| {
            if (self.message.text().len != 0) std.log.err("{s}", .{self.message.text()});
            return err;
        }
        const state = try self.request(a, "state", .{});
        const jobs = try self.request(a, "job.list", .{});
        const result = if (j.get(try j.field(state, "comps"), self.key) != null)
            self.request(a, "observe", .{ .id = j.int(self.id), .request = try self.sample(a) }) catch |err| switch (err) {
                error.UnsupportedTransport => j.V.null,
                else => return err,
            }
        else
            j.V.null;
        const line = try std.json.Stringify.valueAlloc(a, .{
            .id = self.id,
            .revision = try j.field(state, "revision"),
            .selected = self.selection.value.keys,
            .preview = self.preview,
            .editor = self.picker.standalone,
            .jobs = (try j.list(try j.field(jobs, "jobs"))).len,
            .display = self.readout(),
            .menuReads = self.panel.menu_reads,
            .menuReused = self.panel.menu_reused,
            .controls = self.controls,
            .properties = self.metrics,
            .observation = result,
        }, .{});
        try std.Io.File.stdout().writeStreamingAll(io, line);
        try std.Io.File.stdout().writeStreamingAll(io, "\n");
    }
};
