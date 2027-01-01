//! Read the committed editor view while the session gate is held. A playback
//! stream may start before the first draw. Looking up its inputs must never
//! select the editor, create a gesture context or adopt a stroke draft.
const std = @import("std");
const j = @import("../values.zig");
const Graph = @import("../evaluation/evaluate.zig").Graph;
const bindings = @import("bindings.zig");
const selection = @import("selection.zig");
const views = @import("views.zig");
const S = j.S;
const V = j.V;

/// The stream already owns the names and composition id. Keep no borrowed
/// pointers here. A different identity means the original source is gone.
pub const Stamp = struct {
    identity: u128,
    provider: [64]u8,
    context: ?u64,
    instances: u64,
};

fn declaration(g: *Graph, id: i64, editor: S) !V {
    const entry = try g.editor(id, editor);
    if (!Graph.canMonitor(entry)) return error.MonitorUnavailable;
    return entry;
}

/// No settings copies, schema expansion, or heap allocations on the steady
/// path. Check package availability even if the work revision is unchanged.
pub fn stamp(host: anytype, space: S, id: i64, editor: S, observer: S, view_id: S) !Stamp {
    const owner = host.spaces.get(space) orelse return error.MissingSpace;
    const live = host.views.mounted(space, observer, view_id) orelse return error.MissingView;
    if (live.status.id != id) return error.ViewTargetMismatch;
    // Only the decimal composition key is allocated by Graph.editor. A cold
    // module check may need additional temporary storage for diagnostics.
    var key: [32]u8 = undefined;
    var buffer = std.heap.FixedBufferAllocator.init(&key);
    var temp = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    defer temp.deinit();
    var modules = owner.modules;
    modules.a = temp.allocator();
    var detail: ?S = null;
    var g = Graph{ .a = buffer.allocator(), .snapshot = owner.store.current(), .modules = &modules, .detail = &detail };
    defer g.deinit();
    const entry = try declaration(&g, id, editor);
    const provider = editor[0..std.mem.findScalar(u8, editor, '/').?];
    const top = host.navigation.topFor(.{ .space = space, .observer = observer, .view_id = view_id, .shared = true });
    const context = host.gestures.registered(space, observer, view_id, id, editor);
    // Registered contexts already track their own declared instances through
    // Gestures.statesChanged. Before the first draw use the slot's data clock.
    return .{
        .identity = (@as(u128, live.opened) << 64) | top.route,
        .provider = modules.digest(provider).?[0..64].*,
        .context = if (context) |c| c.generation else null,
        .instances = if (context == null and j.get(entry, "bindings") != null) live.data_generation else 0,
    };
}

/// Resolve exactly the private settings and bound instances that an idle
/// observation would use. Only the returned JSON survives the session gate.
pub fn resolve(host: anytype, a: j.A, space: S, id: i64, editor: S, observer: S, view_id: S) !V {
    const owner = host.spaces.get(space) orelse return error.MissingSpace;
    const record = host.views.get(space, observer, view_id) orelse return error.MissingView;
    if (record.id != id) return error.ViewTargetMismatch;
    var temp = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    defer temp.deinit();
    const scratch = temp.allocator();
    var modules = owner.modules;
    modules.a = scratch;
    var detail: ?S = null;
    var g = Graph{ .a = scratch, .snapshot = owner.store.current(), .pinned = owner.store.head, .modules = &modules, .detail = &detail };
    defer g.deinit();
    const entry = try declaration(&g, id, editor);
    const spec = try bindings.expanded(scratch, &modules, entry);
    const context = host.gestures.registered(space, observer, view_id, id, editor);
    const private = if (context) |c| c.settings else j.empty;
    const previous = if (context) |c| c.sources else j.empty;
    const mounted = try bindings.read(scratch, j.get(entry, "bindings") orelse j.empty, private, record.states);
    const values = try j.field(try j.comp(scratch, g.snapshot, id), "values");
    const sources = try selection.sourceIds(scratch, spec, values);
    return j.clone(a, try selection.restored(&g, spec, mounted, values, previous, sources));
}

test "monitor snapshots read committed named settings before and after first draw" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const Space = struct { store: @import("../environment/store.zig").Store, modules: @import("../registry/modules.zig").Modules };
    var space = Space{ .store = try .blank(t.allocator), .modules = .{ .a = a, .runtime = undefined, .cache_dir = "" } };
    defer space.store.deinit();
    var host = struct {
        spaces: std.StringHashMapUnmanaged(*Space) = .empty,
        views: views.Registry = .{},
        gestures: @import("../editing/gestures.zig").Gestures = .{},
        navigation: @import("../navigation/navigation.zig").Navigation = .{},
    }{};
    defer host.views.deinit();
    defer host.navigation.deinit();
    defer host.gestures.deinit();
    try host.spaces.put(a, "s", &space);
    var pkg: @import("../registry/modules_manifest.zig").Package = undefined;
    pkg.manifest = try std.json.parseFromSliceLeaky(V, a,
        \\{"editors":{"mix":{"target":"test","as":"audio","presentation":{"monitor":true},
        \\"schema":{"type":"object","fields":{"scale":{"type":"integer","default":3}}},
        \\"bindings":{"bus":{"type":"test/bus","instance":"main"}}},
        \\"plain":{"target":"test","as":"audio"},"other":{"target":"other"}},
        \\"projection":"sample","schema":{"type":"object","fields":{
        \\"left":{"type":"ref","format":"sample"},"right":{"type":"ref","format":"sample"}}},
        \\"viewTypes":{"bus":{"type":"object","fields":{"solo":{"type":"string"}}}}}
    , .{});
    pkg.sha256 = @splat('0');
    var entry: @TypeOf(space.modules.packages.values()[0].*) = .{ .pkg = &pkg, .origin = undefined, .ready = true };
    try space.modules.packages.put(a, "test", &entry);
    var work = try j.copy(a, space.store.current());
    try work.object.put(a, "next", j.int(3));
    try work.object.put(a, "comps", try std.json.parseFromSliceLeaky(V, a,
        \\{"1":{"id":1,"plugin":"test","title":"Mix","values":{"left":0,"right":0}},
        \\"2":{"id":2,"plugin":"test","title":"Main","values":{"left":1,"right":1}}}
    , .{}));
    try space.store.commit(work);
    const key = try j.obj(a, .{ .space = j.string("s"), .observer = j.string("a"), .viewId = j.string("v") });
    var create = try j.copy(a, key);
    try create.object.put(a, "id", j.int(1));
    _ = try host.views.call(&host, a, "view.create", create);
    try t.expectError(error.MissingView, resolve(&host, a, "s", 1, "test/mix", "b", "v"));
    try t.expectError(error.ViewTargetMismatch, stamp(&host, "s", 2, "test/mix", "a", "v"));
    try t.expectError(error.EditorTargetMismatch, stamp(&host, "s", 1, "test/other", "a", "v"));
    try t.expectError(error.MonitorUnavailable, resolve(&host, a, "s", 1, "test/plain", "a", "v"));
    const first = try stamp(&host, "s", 1, "test/mix", "a", "v");
    const initial = try resolve(&host, a, "s", 1, "test/mix", "a", "v");
    try t.expectEqual(3, try j.number(try j.field(initial, "scale")));
    try t.expectEqualStrings("", try j.str(try j.field(initial, "bus"), "solo"));
    try t.expectEqual(0, host.gestures.contexts.items.len);
    var change = try j.copy(a, key);
    try change.object.put(a, "position", try j.obj(a, .{ .t = j.int(1) }));
    _ = try host.views.call(&host, a, "view.update", change);
    try t.expectEqual(first, try stamp(&host, "s", 1, "test/mix", "a", "v"));
    try change.object.put(a, "states", try std.json.parseFromSliceLeaky(V, a,
        \\{"main":{"type":"test/bus","value":{"solo":"drums"}}}
    , .{}));
    _ = try host.views.call(&host, a, "view.update", change);
    const second = try stamp(&host, "s", 1, "test/mix", "a", "v");
    try t.expect(second.identity == first.identity and second.instances != first.instances);
    const slot = try @import("slot.zig").Slot.parseShared(key);
    const c = try host.gestures.context(slot, 1, "test/mix");
    try c.remember(bindings.declarations(&space.modules, "test/mix"));
    try c.save(try j.obj(a, .{ .scale = j.int(5) }), j.empty);
    const active = try stamp(&host, "s", 1, "test/mix", "a", "v");
    const mounted = try resolve(&host, a, "s", 1, "test/mix", "a", "v");
    try t.expectEqual(5, try j.number(try j.field(mounted, "scale")));
    try change.object.put(a, "states", try std.json.parseFromSliceLeaky(V, a,
        \\{"other":{"type":"test/bus","value":{"solo":"bass"}}}
    , .{}));
    _ = try host.views.call(&host, a, "view.update", change);
    try t.expectEqual(active, try stamp(&host, "s", 1, "test/mix", "a", "v"));
    try change.object.put(a, "states", try std.json.parseFromSliceLeaky(V, a,
        \\{"main":{"type":"test/bus","value":{"solo":"bass"}}}
    , .{}));
    _ = try host.views.call(&host, a, "view.update", change);
    try t.expect(!std.meta.eql(active, try stamp(&host, "s", 1, "test/mix", "a", "v")));
    _ = try host.views.call(&host, a, "view.close", key);
    try t.expectError(error.MissingView, stamp(&host, "s", 1, "test/mix", "a", "v"));
    _ = try host.views.call(&host, a, "view.create", create);
    try t.expect(first.identity != (try stamp(&host, "s", 1, "test/mix", "a", "v")).identity);
    try t.expectEqualStrings("drums", try j.str(try j.field(mounted, "bus"), "solo"));

    // Replacing only the parent's position must preserve this occurrence.
    // A second edge to the same mix is a different occurrence.
    const document = @import("document.zig");
    var routed = try document.capture(&host, a, key);
    try routed.object.put(a, "trail", try std.json.parseFromSliceLeaky(V, a,
        \\[{"target":2,"source":1,"path":"/left","mapped":false,"position":{},
        \\  "request":{"position":{}},"hit":{},"focus":{"path":"","keys":[]},"states":{},"editors":{}}]
    , .{}));
    _ = try document.apply(&host, a, key, routed, false, false);
    const left = try stamp(&host, "s", 1, "test/mix", "a", "v");
    const parent = &(try j.field(routed, "trail")).array.items[0];
    try parent.object.put(a, "position", try j.obj(a, .{ .t = j.int(3) }));
    _ = try document.apply(&host, a, key, routed, false, false);
    try t.expectEqual(left.identity, (try stamp(&host, "s", 1, "test/mix", "a", "v")).identity);
    try parent.object.put(a, "path", j.string("/right"));
    _ = try document.apply(&host, a, key, routed, false, false);
    try t.expect(left.identity != (try stamp(&host, "s", 1, "test/mix", "a", "v")).identity);
    var prefs = @import("../registry/availability.zig").Preferences{};
    defer prefs.deinit();
    try prefs.names.put(prefs.arena.allocator(), "test", {});
    space.modules.preferences = &prefs;
    try t.expectError(error.PluginDisabled, stamp(&host, "s", 1, "test/mix", "a", "v"));
}
