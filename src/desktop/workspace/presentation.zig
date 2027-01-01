//! Resolve the same source and declared view settings for layout, monitoring and playback.
const std = @import("std");
const nui = @import("nanoui");
const ui = nui.ui;
const host = @import("session");
const j = host.j;
const audio = host.playback;
const Picker = @import("../inspector/inspector_picker.zig").Picker;
const S = j.S;
const eq = j.eq;
const Desk = @import("../studio.zig").Desk;

const Source = struct { label: S, editor: ?S = null, player: ?S = null, present: S };

fn canTouch(d: *Desk, name: S) bool {
    const spec = Picker.spec(d.plugins(), name) orelse return false;
    const flag = j.get(spec, "pointer") orelse return false;
    return flag == .bool and flag.bool;
}

const Presentation = struct {
    comp: j.V,
    manifest: j.V,
    spec: j.V,
    format: S,
    present: S,
    players: audio.players.Options,
    sources: std.ArrayList(Source),
    mode: usize,
};

// Resolve on a monitor redraw or when playback actually starts. A
// transport on its own needs no image, editor, canvas or decoder.
pub fn resolve(d: *Desk, c: *ui.Context, mods: []const j.V) !Presentation {
    const a = c.alloc();
    const comp = try j.comp(a, (try d.snapshot()).value, d.active);
    const plugin = try j.str(comp, "plugin");
    const m = d.plugins().manifest(plugin) orelse return error.MissingPackage;
    const format = try j.str(m, "projection");
    const spec = d.plugins().format(format) orelse return error.UnknownFormat;
    const present = j.str(spec, "present") catch "opaque";
    var sources: std.ArrayList(Source) = .empty;
    try sources.append(a, .{ .label = "结果", .present = present });
    const players = try audio.players.options(a, d.plugins(), plugin, format, present, mods);
    for (players.views) |p| {
        const player = try j.field(p, "player");
        try sources.append(a, .{ .label = try j.str(p, "title"), .present = try j.str(player, "as"), .player = try j.str(p, "name") });
    }
    for (try j.list(try d.plugins().selectEditors(a, plugin, .standalone))) |key| {
        const name = try j.text(key);
        const editor = Picker.spec(d.plugins(), name) orelse continue;
        try sources.append(a, .{ .label = Picker.title(d.plugins(), name), .editor = name, .present = try j.str(editor, "as") });
    }
    // View identity belongs to the provider. Reordering, installing or
    // removing unrelated providers cannot redirect a gesture.
    var mode: usize = 0;
    if (eq(present, "opaque") or eq(present, "bytes") or eq(present, "value")) {
        const touchable = for (sources.items) |s| {
            if (s.editor) |name| if (canTouch(d, name)) break true;
        } else false;
        for (sources.items[1..], 1..) |candidate, i| {
            // Layers and data have no picture of their own. Their editor
            // is the picture, so the first click already works.
            if (players.sound == .none and !eq(present, "bytes") and touchable) {
                if (candidate.editor == null or !canTouch(d, candidate.editor.?)) continue;
                mode = i;
                break;
            }
            if (players.sound == .player) {
                if (!eq(candidate.player orelse "", players.sound.player)) continue;
            } else if (audio.players.audible(candidate.present)) continue;
            mode = i;
            break;
        }
    }
    if (d.view_key.text().len != 0) {
        for (sources.items, 0..) |source, i| {
            if (eq(d.view_key.text(), source.editor orelse source.player orelse "#projection")) {
                mode = i;
                break;
            }
        } else {
            d.view_key.clear();
            d.stage.cancel();
        }
    }

    return .{ .comp = comp, .manifest = m, .spec = spec, .format = format, .present = present, .players = players, .sources = sources, .mode = mode };
}

pub fn monitorSettings(d: *Desk, editor: S) j.V {
    const key = d.mount.key;
    return d.session().gestures.savedSettings(d.space, key.observer, key.view_id, d.active, editor) orelse j.empty;
}

/// An editor's picture alone does not imply that it supplies continuous audio.
pub fn audioMonitor(d: *Desk, editor: ?S) ?S {
    const name = editor orelse return null;
    const spec = Picker.spec(d.plugins(), name) orelse return null;
    const hints = j.get(spec, "presentation") orelse return null;
    const flag = j.get(hints, "monitor") orelse return null;
    return if (flag == .bool and flag.bool) name else null;
}

/// Resolve the selected provider only while rebuilding the GUI tree.
/// The service never receives the composition's private values.
pub fn monitorDeclaration(d: *Desk, c: *ui.Context, hints: *host.viewBindings.Presentation) !j.V {
    if (d.active == 0) return j.empty;
    const a = c.alloc();
    const mods = try j.list(try d.plugins().list(a));
    const info = resolve(d, c, mods) catch |err| switch (err) {
        error.MissingComposition, error.MissingPackage, error.UnknownFormat => return j.empty,
        else => return err,
    };
    const source = info.sources.items[info.mode];
    // Use the same choice as Play. An editor may supply a private monitor
    // mix. Only the device can be prepared in that case, never a guessed
    // projection in place of the monitor.
    const monitor = audioMonitor(d, source.editor);
    const player: ?S = if (monitor != null) null else if (audio.players.audible(source.present) and source.player != null)
        source.player
    else switch (info.players.sound) {
        .native => "",
        .player => |name| name,
        .none, .ambiguous => null,
    };
    d.play.audible = monitor != null or player != null;
    if (d.play.audible) d.prepareOutput();
    d.play.preparation.select(d, a, player);
    const spec = if (source.editor) |key| Picker.spec(d.plugins(), key) orelse j.empty else j.empty;
    return j.obj(a, .{
        .format = j.string(info.format),
        .present = j.string(source.present),
        .editor = j.string(source.editor orelse ""),
        .player = j.string(source.player orelse ""),
        .request = j.get(info.spec, "request") orelse j.empty,
        .bindings = j.get(spec, "bindings") orelse j.empty,
        .editorPresentation = if (source.editor) |key| try hints.resolve(a, key, spec, monitorSettings(d, key)) else j.empty,
        .presentation = j.get(info.manifest, "presentation") orelse j.empty,
    });
}
