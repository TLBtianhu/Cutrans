//! Paint the selected projection, player or editor and its controls in the monitor.
const std = @import("std");
const nui = @import("nanoui");
const ui = nui.ui;
const host = @import("session");
const j = host.j;
const inspector = @import("inspector");
const T = inspector.theme;
const Canvas = @import("../canvas.zig").Canvas;
const Picker = @import("../inspector/inspector_picker.zig").Picker;
const localSource = @import("../inspector/inspector_settings.zig").localSource;
const kit = nui.kit;
const named = @import("desk_views.zig");
const S = j.S;
const ctl = @import("../controls.zig");
const errors = @import("../errors.zig");
const button = ctl.button;
const eq = j.eq;
const Desk = @import("../studio.zig").Desk;
const presentation = @import("presentation.zig");
const transport = @import("transport.zig");

const ratios = [_]f32{ 0, 16.0 / 9.0, 9.0 / 16.0, 1, 4.0 / 3.0 };
const ratio_names = [_]S{ "自由", "16:9", "9:16", "1:1", "4:3" };

/// An automatic fit is local to this presentation. Do not write a resolved
/// ratio back into the view or apply projection hints to an editor's canvas.
fn automaticAspect(manifest: j.V, spec: j.V, present: S) f32 {
    const hint = named.State.scalar(j.get(manifest, "presentation") orelse .null, "aspect", 0);
    if (hint > 0 and @as(f32, @floatCast(hint)) > 0) return @floatCast(hint);
    const fallback: f32 = if (eq(present, "av")) ratios[1] else 0;
    const fields = j.get(j.get(spec, "request") orelse .null, "fields") orelse return fallback;
    const clock = j.str(j.get(fields, "t") orelse .null, "type") catch "";
    if (!eq(present, "av") and !eq(clock, "number") and !eq(clock, "integer")) return fallback;
    const w = named.State.scalar(j.get(fields, "width") orelse .null, "default", 0);
    const h = named.State.scalar(j.get(fields, "height") orelse .null, "default", 0);
    return if (w > 0 and h > 0) @floatCast(w / h) else fallback;
}

/// The view settings an editor declared, next to the picture they act on.
fn toolStrip(d: *Desk, c: *ui.Context, comp: j.V, manifest: j.V, name: S, revision: i64, width: f32) !void {
    const a = c.alloc();
    const spec = Picker.spec(d.plugins(), name) orelse return;
    const schema = try host.viewBindings.expanded(a, d.plugins(), spec);
    const fields = j.get(schema, "fields") orelse return;
    const first = j.get(spec, "tools");
    if (fields.object.count() == 0 or (first != null and first.?.array.items.len == 0)) return;
    const args: @import("../canvas.zig").Args = .{ .session = d.session(), .space = d.space, .id = d.active, .revision = revision, .observer = d.mount.key.observer, .view_id = d.mount.key.view_id, .shared = true, .editor = name };
    const settings = try d.stage.readSettings(a, args);
    const snapshot = try d.snapshot();
    var lookup = host.choices.Lookup{ .snapshot = snapshot.value, .pinned = snapshot, .modules = d.plugins(), .id = d.active };
    if (d.tools == null) d.tools = .init(std.heap.page_allocator);
    const event = try d.tools.?.strip(c, .{
        .id = name,
        .title = "",
        .tools_first = first,
        .schema = schema,
        .logic = settings,
        .local_source = try localSource(&lookup, manifest, comp),
        .revision = @intCast(revision),
    }, width);
    if (event == .commit) _ = try d.stage.view(a, args, try host.patchValues(a, settings, event.commit.patches));
}

fn kindName(present: S) S {
    const names = .{ .{ "image", "画面" }, .{ "audio", "声音" }, .{ "av", "音画" }, .{ "value", "数据" }, .{ "bytes", "文件" } };
    inline for (names) |pair| if (eq(present, pair[0])) return pair[1];
    return "自定义投影";
}

/// Some compositions are nothing but a file with settings. Name the field
/// that holds it, so the stage can ask for the file instead of showing an
/// empty picture. Anything with rows or sources has content of its own.
fn material(manifest: j.V) ?S {
    const fields = j.get(j.get(manifest, "schema") orelse return null, "fields") orelse return null;
    var found: ?S = null;
    for (fields.object.keys(), fields.object.values()) |name, spec| {
        const kind = j.str(spec, "type") catch return null;
        if (eq(kind, "asset")) {
            if (found != null) return null;
            found = name;
        } else for ([_]S{ "array", "object", "ref", "member", "local", "resource" }) |other| if (eq(kind, other)) return null;
    }
    return found;
}

pub fn fillAt(d: *Desk, c: *ui.Context, name: S, path: S, revision: i64) !void {
    const a = c.alloc();
    const added = try d.call(a, "asset.import", .{ .space = j.string(d.space), .path = j.string(path) });
    const change = try j.obj(a, .{
        .op = j.string("replace"),
        .path = j.string(try a.print("/{s}", .{name})),
        .value = try j.field(added, "id"),
    });
    const list = try a.alloc(j.V, 1);
    list[0] = change;
    try d.submit(c, "patch", try j.obj(a, .{
        .space = j.string(d.space),
        .id = j.int(d.active),
        .revision = j.int(revision),
        .patches = j.V{ .array = std.array_list.Managed(j.V).fromOwnedSlice(a, list) },
    }));
}

fn askForFile(d: *Desk, c: *ui.Context, manifest: j.V, name: S) !void {
    const ink = T.palette(c);
    const a = c.alloc();
    const spec = try j.field(try j.field(try j.field(manifest, "schema"), "fields"), name);
    const box = ui.div(c).sizeFull().center().gap(12).p(20).clip();
    defer box.end();
    ctl.tile(c, "square.and.arrow.down", 54, false);
    ui.text(c, try a.print("还没有「{s}」", .{j.str(spec, "title") catch name}), ink.title);
    const about = ui.div(c).maxW(360);
    var words = ink.body;
    words.wrap = true;
    ui.text(c, j.str(spec, "description") catch "这份合成的内容来自一个文件。", words);
    about.end();
    if (button(c, "选择文件…", .{ .icon = "folder", .target = ctl.target("stage", "import") })) {
        try d.dialog.open(.material, name, .{ .title = "选择要导入的素材", .button = "导入" });
        c.changed = true;
    }
    ui.text(c, "也可以把文件拖到这里", ink.detail);
}

pub fn draw(d: *Desk, c: *ui.Context, mods: []const j.V, stage_width: f32) !void {
    const ink = T.palette(c);
    const a = c.alloc();
    const session_ = d.session();
    const info = try presentation.resolve(d, c, mods);
    const comp = info.comp;
    const m = info.manifest;
    const spec = info.spec;
    const format = info.format;
    const present = info.present;
    const players = info.players;
    const sources = info.sources;
    var mode = info.mode;
    const original_mode = mode;
    if (d.review) |review| {
        const head = T.chrome(ui.div(c).h(44).wFull().row().itemsCenter().px(10).gap(8).clip());
        defer head.end();
        const label = ui.div(c).grow().clip();
        ui.text(c, c.print("只读帧 #{d}  ·  {d} × {d}", .{ review.frame, review.picture.width, review.picture.height }), ink.number);
        label.end();
        d.backdrop.button(c, stage_width < 480, ctl.target("stage", "backdrop"));
        if (button(c, "返回现场", .{ .target = ctl.target("stage", "dismissFrame") }) or
            c.input.key == .escape or c.shortcut(.{ .key = ui.Shortcut.escape }))
        {
            d.queueReview(null);
            c.changed = true;
        }
    } else {
        const head = ui.div(c).h(44).wFull().row().itemsCenter().px(10).gap(5).clip().bg(ink.page).gradient(ink.page.mix(ink.dark, 0.25));
        defer head.end();
        const many = sources.items.len > 1;
        if (many and T.iconTarget(c, "chevron.left", "上一个视图", true, ctl.target("stage", "previous"))) {
            mode = (mode + sources.items.len - 1) % sources.items.len;
            d.stage.cancel();
        }
        const label = sources.items[mode].label;
        const name_w = @max(84, @min(stage_width - 250, c.size.w * 0.2));
        const source_name = ui.div(c).h(28).maxW(name_w).px(6).row().itemsCenter().gap(5).rounded(6).clip().control().tooltip(if (many) "选择视图" else label, .{});
        const picked = if (many) c.interact(source_name.index, .{ .focusable = true }) else null;
        if (picked) |it| {
            ui.access.describe(c, source_name.index, .{ .role = .menu_button, .label = "视图", .value = label, .target = ctl.target("stage", "views") });
            T.row(source_name, it, false);
            if (it.clicked) d.views_open = !d.views_open;
        }
        const words = ui.div(c).maxW(name_w - 26).clip();
        ui.text(c, label, ink.number);
        words.end();
        if (many) ui.icon(c, "chevron.down", .{ .size = 9, .weight = .bold, .color = ink.quiet });
        source_name.end();
        if (many and T.iconTarget(c, "chevron.right", "下一个视图", true, ctl.target("stage", "next"))) {
            mode = (mode + 1) % sources.items.len;
            d.stage.cancel();
        }
        if (picked) |it| if (d.views_open) {
            const items = try a.alloc(kit.MenuItem, sources.items.len);
            for (items, sources.items, 0..) |*item, source, i| item.* = .{
                .label = source.label,
                .checked = i == mode,
                .id = source.editor orelse source.player orelse "result",
            };
            if (kit.menu(c, "views", &d.views_open, it.rect, items, .{ .width = 230 })) |i| {
                mode = i;
                d.stage.cancel();
            }
        };
        ui.spacer(c);
        if (stage_width >= 390) {
            const type_name = ui.div(c).tooltip(format, .{});
            ui.text(c, kindName(present), ink.detail);
            type_name.end();
        }
        const selected = sources.items[mode];
        if (eq(selected.present, "av") or eq(selected.present, "image"))
            d.backdrop.button(c, stage_width < 480, ctl.target("stage", "backdrop"));
        if (selected.editor == null and (eq(selected.present, "av") or eq(selected.present, "image"))) {
            const title = if (d.framing) |index| ratio_names[index] else "自动";
            if (button(c, title, .{ .width = 60, .target = ctl.target("stage", "aspect") }))
                d.framing = if (d.framing) |index| (if (index == 0) null else (index + 1) % ratios.len) else 1;
        }
    }
    const source = sources.items[mode];
    if (mode != original_mode) {
        d.view_key.set(source.editor orelse source.player orelse "#projection");

        c.changed = true;
    }
    // Do not keep playing a different editor's mix after a local or remote
    // change of view. A follower deliberately keeps the chosen source.
    const listening = presentation.audioMonitor(d, source.editor);
    if (d.play.role == .owner and !eq(d.play.monitor.text(), listening orelse "")) transport.stop(d);
    const revision = d.currentRevision();
    if (source.editor) |name| {
        if (d.editor) |*ed| {
            ed.staged = name;
            // The default presentation may be a player, or a different
            // editor from Session's last active one. Apply the entry hint
            // to the first stage editor, never on a redraw or return.
            if (!ed.focused_stage) if (ed.views.initial_selection) |path| {
                ed.focused_stage = true;
                const active = session_.gestures.selectedEditor(.{ .space = d.space, .observer = d.mount.key.observer, .view_id = d.mount.key.view_id, .shared = true }, d.active);
                if (!eq(active orelse "", name))
                    try session_.gestures.focusMember(session_, a, d.space, d.mount.key.observer, d.mount.key.view_id, d.active, name, path);
            };
        }
        if (d.review == null) try toolStrip(d, c, comp, m, name, revision, stage_width);
    }
    if (source.editor != null or d.review != null or d.frontend.plan.fps == null) d.play.preparing = false;
    if (d.review) |review| {
        review.show(c, d.backdrop);
    } else {
        const content = ui.div(c).sizeFull().clip();
        defer content.end();
        const file = if (source.editor == null) material(m) else null;
        if (file) |name| {
            c.acceptDrop(content.index);
            if (c.dropAt(content.index)) |drop| if (drop.urls.len != 0) if (try inspector.filePath(a, drop.urls[0])) |path| {
                try fillAt(d, c, name, path, revision);
                c.changed = true;
            };
        }
        const held = if (file) |name| j.get(try j.field(comp, "values"), name) else null;
        const empty = file != null and (held == null or held.? == .null or (held.? == .integer and held.?.integer == 0));
        if (empty) d.play.preparing = false;
        if (empty) try askForFile(d, c, m, file.?) else if (eq(source.present, "image") or eq(source.present, "av")) {
            var seek_serial = d.play.seek_count;
            if (transport.currentAudio(d)) |stream| {
                if (stream.sound.queue) |q| seek_serial +%= q.applied_seek.load(.acquire);
            }
            // A display-only layer beneath the fitted image. It never
            // enters the observed pixels, pointer geometry or playback.
            const aspect = if (source.editor != null) 0 else if (d.framing) |index| ratios[index] else automaticAspect(m, spec, source.present);
            const under = ui.canvas(c, .{ .absolute = true, .width = .fill, .height = .fill });
            d.backdrop.paint(under, Canvas.fit(.{ .w = under.size.w, .h = under.size.h }, aspect), 12);
            const editing = d.stage.active();
            d.stage.show(c, .{ .fps = d.frontend.plan.fps, .playing = d.play.playing, .seek_serial = seek_serial, .session = session_, .space = d.space, .id = d.active, .revision = revision, .t = d.play.t, .observer = d.mount.key.observer, .view_id = d.mount.key.view_id, .shared = true, .aspect = aspect, .image_only = source.editor == null and source.player == null and host.media.supportsSignal(spec), .editor = source.editor, .player = source.player }) catch |err| {
                d.play.preparing = false;
                ctl.hint(c, "暂时没有画面", errors.message(a, err, if (d.stage.reason().len != 0) d.stage.reason() else session_.reason(d.space)));
            };
            d.ruler.monitor = d.stage.monitor;
            // Monitor controls (e.g. solo) can change while the device is running.
            if (!editing and d.stage.active() and d.play.playing and listening == null) {
                transport.stop(d);
                if (session_.views.get(d.space, d.mount.key.observer, d.mount.key.view_id)) |record| {
                    if (d.frontend.plan.bindings.cursor()) |key| d.play.t = named.State.scalar(record.position, key, d.play.t);
                }
            }
        } else if (eq(source.present, "audio")) {
            if (source.editor != null) {
                // The waveform reads the projection or a named player. It
                // cannot stand in for an audio-only editor's private mix.
                ctl.hint(c, source.label, if (listening != null) "此编辑器只提供声音，可在当前视图试听。" else "此编辑器只提供声音。");
            } else if (try d.wave.show(c, session_, d.space, d.active, revision, d.play.t, source.player, &d.ruler, d.play.playing)) |pos| try transport.move(d, pos);
        } else if (eq(source.present, "value")) {
            var req = try j.obj(a, .{ .space = j.string(d.space), .id = j.int(d.active), .request = if (Canvas.timed(spec)) try j.obj(a, .{ .t = j.V{ .float = d.play.t } }) else j.empty });
            if (source.player) |player| try req.object.put(a, "player", j.string(player));
            try req.object.put(a, "revision", j.int(revision));
            const lines = try d.value.lines(c, session_, req, d.play.playing, d.play.seek_count);
            const frame = T.surface(ui.div(c).sizeFull(), .well, 2, null);
            defer frame.end();
            _ = frame.content.p(20).scrollY().gap(6);
            const style: ui.TextStyle = .{ .mono = true, .size = 13, .color = ink.accent, .wrap = true };
            var it = std.mem.splitScalar(u8, lines, '\n');
            while (it.next()) |s| ui.text(c, s, style);
        } else if (players.sound == .ambiguous) {
            ctl.hint(c, "请选择音频播放器", try a.print("可用上方箭头切换到 {s}", .{try players.names(a)}));
        } else ctl.hint(c, "这份结果没有直接画面", if (sources.items.len > 1) "用上方的视图菜单换一种看法" else "它提供给其他合成使用");
    }
}
