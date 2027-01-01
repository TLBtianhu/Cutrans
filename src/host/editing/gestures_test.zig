//! Gesture isolation, stale observations and concurrent view changes.
const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const eq = j.eq;
const field = j.field;
const Arena = std.heap.ArenaAllocator;
const eval = @import("../evaluation/evaluate.zig");
const Graph = eval.Graph;
const Modules = @import("../registry/modules.zig").Modules;
const Slot = @import("../views/slot.zig").Slot;
const gesture_state = @import("gesture_state.zig");
const Frame = gesture_state.Frame;
const Stroke = gesture_state.Stroke;
const Point = gesture_state.Point;
const Gestures = @import("gestures.zig").Gestures;

test "a canvas captures only its own slot, editor, target and finite in-bounds press" {
    var arena = Arena.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var gestures = Gestures{};
    defer gestures.deinit();
    const key = Slot{ .space = "s", .observer = "alice", .view_id = "left" };
    const ctx = try gestures.context(key, 7, "test/one");
    const other = try gestures.context(key, 7, "test/two");
    ctx.focus = .selected;
    try ctx.save(try j.obj(a, .{ .guides = V{ .bool = true } }), j.empty);
    try std.testing.expect(ctx != other);
    try std.testing.expect(ctx == try gestures.context(key, 7, "test/one"));
    const args = try j.obj(a, .{ .space = j.string("s"), .observer = j.string("alice"), .viewId = j.string("left") });
    const selected_view = try gestures.selected(try Slot.parse(args)).?.describe(a);
    try std.testing.expect((try field(try field(selected_view, "settings"), "guides")).bool);
    const request = try j.obj(a, .{ .width = j.int(40), .height = j.int(16) });
    var point = try j.obj(a, .{ .x = j.int(0), .y = j.int(0) });
    try std.testing.expect(try Point.parse(point, request) != null);
    try point.object.put(a, "x", j.int(40));
    try std.testing.expect(try Point.parse(point, request) == null);
    try point.object.put(a, "y", .{ .float = std.math.nan(f64) });
    try std.testing.expectError(error.InvalidCoordinate, Point.parse(point, request));
    var attached = key;
    attached.client = "external";
    const attached_ctx = try gestures.context(attached, 7, "test/one");
    try std.testing.expect(attached_ctx != ctx);
    gestures.dropObserver("s", "alice");
    try std.testing.expectEqual(1, gestures.contexts.items.len);
    gestures.disconnect("external");
    try std.testing.expectEqual(0, gestures.contexts.items.len);
}

test "a first draw can be superseded before a view exists, without expiring another client" {
    var arena = Arena.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var owner = Gestures{};
    defer owner.deinit();
    var detail: ?S = null;
    const left = Slot{ .space = "s", .observer = "alice", .view_id = "left" };
    var remote = left;
    remote.client = "mcp-1";
    var slow = try owner.fork(a, left);
    defer slow.deinit();
    defer owner.retire(&slow);
    var peer = try owner.fork(a, remote);
    defer peer.deinit();
    defer owner.retire(&peer);
    var latest = try owner.fork(a, left);
    defer latest.deinit();
    defer owner.retire(&latest);
    const peer_ctx = try peer.context(remote, 7, "test/one");
    peer_ctx.focus = .selected;
    const latest_ctx = try latest.context(left, 8, "test/two");
    latest_ctx.focus = .selected;
    try std.testing.expect(peer.serial != latest.serial);
    try owner.checkSlot(&latest, a, j.empty, &detail);
    owner.mergeSlot(&latest);
    try owner.checkSlot(&peer, a, j.empty, &detail);
    owner.mergeSlot(&peer);
    _ = try slow.context(left, 7, "test/one");
    try std.testing.expectError(error.StaleInput, owner.checkSlot(&slow, a, j.empty, &detail));
    try std.testing.expectEqual(8, owner.selected(left).?.id);
    try std.testing.expectEqual(7, owner.selected(remote).?.id);

    owner.dropObserver("s", "alice");
    var closing = try owner.fork(a, left);
    defer closing.deinit();
    defer owner.retire(&closing);
    owner.cancelObserver("s", "alice");
    try std.testing.expectError(error.StaleInput, owner.checkSlot(&closing, a, j.empty, &detail));
    try std.testing.expect(owner.selected(left) == null);
    try std.testing.expectEqual(7, owner.selected(remote).?.id);
}

test "a delayed interaction edits a private stroke and cannot cancel a later one" {
    var arena = Arena.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var owner = Gestures{};
    defer owner.deinit();
    var detail: ?S = null;
    const slot = Slot{ .space = "s", .observer = "alice", .view_id = "left" };
    const c = try owner.context(slot, 7, "test/one");
    c.focus = .selected;
    const f = try Frame.create(45, 2);
    owner.serial = 45;
    c.frame = f;
    f.request = try j.obj(f.arena.allocator(), .{ .width = j.int(60) });
    f.stroke = try Stroke.create(j.empty, j.empty, j.empty, .{ .x = j.int(9), .y = j.int(5), .pressure = j.int(1) });
    var delayed = try owner.fork(a, slot);
    defer delayed.deinit();
    defer owner.retire(&delayed);
    const private = delayed.selected(slot).?;
    try std.testing.expect(f == private.frame.?);
    private.frame = try private.frame.?.writable();
    private.frame.?.stroke.?.last.x = j.int(12);
    try std.testing.expectEqual(9, f.stroke.?.last.x.integer);
    try std.testing.expectEqual(45, private.frame.?.token);
    try std.testing.expectEqual(60, (try field(private.frame.?.request, "width")).integer);
    var next = try owner.fork(a, slot);
    defer next.deinit();
    defer owner.retire(&next);
    try owner.checkSlot(&next, a, j.empty, &detail);
    owner.mergeSlot(&next);
    delayed.ticket.?.pointer = 45;
    delayed.ticket.?.failed = true;
    owner.retire(&delayed);
    try std.testing.expectEqual(9, owner.selected(slot).?.active().?.stroke.?.last.x.integer);

    var failed = try owner.fork(a, slot);
    defer failed.deinit();
    failed.ticket.?.pointer = 45;
    failed.ticket.?.failed = true;
    owner.retire(&failed);
    try std.testing.expect(owner.selected(slot).?.frame == null);
}

test "an inspector can sample the same slot without superseding the pointer" {
    var arena = Arena.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var owner = Gestures{};
    defer owner.deinit();
    var detail: ?S = null;
    const slot = Slot{ .space = "s", .observer = "alice", .view_id = "main" };
    var pointer = try owner.fork(a, slot);
    defer pointer.deinit();
    defer owner.retire(&pointer);
    const c = try pointer.context(slot, 7, "test/one");
    c.focus = .selected;
    var sampling = try owner.forkPreview(a, slot);
    defer sampling.deinit();
    defer owner.retire(&sampling);
    var delayed = try owner.forkPreview(a, slot);
    defer delayed.deinit();
    defer owner.retire(&delayed);
    try owner.checkSlot(&sampling, a, j.empty, &detail);
    owner.mergeSlot(&sampling);
    try owner.checkSlot(&pointer, a, j.empty, &detail);
    owner.mergeSlot(&pointer);
    try std.testing.expectError(error.StaleInput, owner.checkSlot(&delayed, a, j.empty, &detail));
    try std.testing.expectEqual(7, owner.selected(slot).?.id);
}

test "read-only editor checks fields it drew, including an upstream input" {
    var arena = Arena.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var owner = Gestures{};
    defer owner.deinit();
    const slot = Slot{ .space = "s", .observer = "alice", .view_id = "left" };
    var observer = try owner.fork(a, slot);
    defer observer.deinit();
    defer owner.retire(&observer);
    const fixture = struct {
        fn snapshot(alloc: A, revision: i64, gain: i64, pan: i64) !V {
            var comps = j.empty;
            try comps.object.put(alloc, "8", try j.obj(alloc, .{
                .values = try j.obj(alloc, .{ .gain = j.int(gain), .pan = j.int(pan) }),
            }));
            return j.obj(alloc, .{ .revision = j.int(revision), .comps = comps });
        }
    };
    var detail: ?S = null;
    var modules: Modules = undefined;
    var g = Graph{ .a = a, .modules = &modules, .detail = &detail, .snapshot = try fixture.snapshot(a, 1, 2, 3) };
    defer g.deinit();
    const t = observer.ticket.?;
    t.observing(&g, 7, null);
    try t.reads.?.inputs.put(a, "gain", .{ .kind = .field, .id = 8, .path = "/gain" });
    try owner.checkSlot(&observer, a, try fixture.snapshot(a, 2, 2, 4), &detail);
    try std.testing.expectError(error.StaleInput, owner.checkSlot(&observer, a, try fixture.snapshot(a, 3, 3, 4), &detail));
    try std.testing.expect(std.mem.find(u8, detail.?, "/gain") != null);
}

test "named view keeps per-connection hit metrics and releases only the departed pointer" {
    const t = std.testing;
    var arena = Arena.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var owner = Gestures{};
    defer owner.deinit();
    const native = Slot{ .space = "s", .observer = "o", .view_id = "v", .shared = true };
    var peer = native;
    peer.actor = "mcp-9";
    const ctx = try owner.context(native, 3, "demo/main");
    ctx.focus = .selected;
    try ctx.save(try j.obj(a, .{ .guide = j.int(1) }), j.empty);
    try t.expectEqual(1, owner.editorGeneration("s", "o", "v", 3, "demo/main"));
    try ctx.publish(try Frame.create(1, 1));
    const remote = try Frame.create(2, 1);
    remote.owner = try remote.arena.allocator().dupe(u8, peer.actor);
    try ctx.publish(remote);
    try t.expect(ctx.owns(1, ""));
    try t.expect(ctx.owns(2, peer.actor));
    try t.expectError(error.InvalidObservation, owner.checkAccess(native, "pointer", try j.obj(a, .{ .observation = j.int(2) })));
    try owner.checkAccess(peer, "pointer", try j.obj(a, .{ .observation = j.int(2) }));
    ctx.activate(1);
    try t.expectEqual(1, ctx.frame.?.token);
    ctx.activate(2);
    remote.stroke = try Stroke.create(j.empty, j.empty, j.empty, .{ .x = j.int(0), .y = j.int(1), .pressure = j.int(1) });
    ctx.clearIdle();
    try t.expect(owner.hasForeignStroke(native));
    try t.expect(!owner.hasForeignStroke(peer));
    try t.expectError(error.GestureInProgress, owner.checkAccess(native, "view.update", j.empty));
    owner.cancelLocal(native);
    owner.cancelObserver("s", "o");
    owner.dropObserver("s", "o");
    try t.expect(ctx.active() != null);
    var passive = try owner.fork(a, native);
    defer passive.deinit();
    defer owner.retire(&passive);
    try t.expect(passive.ticket.?.access == .sample);
    owner.cancelClient(native, peer.actor);
    try t.expect(ctx.active() == null);
    try t.expect(!passive.ticket.?.valid);
    try t.expectEqual(1, owner.contexts.items.len);
    try t.expectEqual(1, (try field(ctx.settings, "guide")).integer);
    owner.dropSlot(native);
    try t.expectEqual(0, owner.contexts.items.len);
}

test "named view dropping another caller's idle metrics does not interrupt an in-flight paint" {
    const t = std.testing;
    var arena = Arena.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var owner = Gestures{ .serial = 2 };
    defer owner.deinit();
    const native = Slot{ .space = "s", .observer = "o", .view_id = "v", .shared = true };
    var remote = native;
    remote.actor = "mcp-4";
    const ctx = try owner.context(native, 3, "demo/main");
    ctx.focus = .selected;
    try ctx.publish(try Frame.create(1, 1));
    const other = try Frame.create(2, 1);
    other.owner = try other.arena.allocator().dupe(u8, remote.actor);
    try ctx.publish(other);
    var painting = try owner.fork(a, remote);
    defer painting.deinit();
    defer owner.retire(&painting);
    owner.cancelLocal(native);
    try t.expect(painting.ticket.?.valid);
    try t.expect(!ctx.owns(1, ""));
    try t.expect(painting.selected(remote).?.owns(1, ""));
    var detail: ?S = null;
    try owner.checkSlot(&painting, a, j.empty, &detail);
    owner.mergeSlot(&painting);
    const merged = owner.selected(remote).?;
    try t.expect(merged.owns(2, remote.actor));
    try t.expect(!merged.owns(1, ""));
    try t.expect(owner.savedSettings("s", "o", "v", 3, "demo/main") != null);
}

test "named view accepts simultaneous first paints but never restores a stale or detached hit" {
    const t = std.testing;
    var arena = Arena.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var owner = Gestures{};
    defer owner.deinit();
    const primary = Slot{ .space = "s", .observer = "o", .view_id = "v", .shared = true };
    var sibling = primary;
    sibling.actor = "peer";
    const snapshot = try j.obj(a, .{ .revision = j.int(4) });
    var detail: ?S = null;
    const Paint = struct {
        fn start(live: *Gestures, alloc: A, slot: Slot) !Gestures {
            var local = try live.forkDraw(alloc, slot, 7, "test/main");
            errdefer local.deinit();
            errdefer live.retire(&local);
            const c = try local.context(slot, 7, "test/main");
            c.frame = try Frame.create(local.serial + 1, 3);
            c.frame.?.owner = slot.actor;
            local.ticket.?.painted = c;
            return local;
        }
    };
    var slow = try Paint.start(&owner, a, primary);
    defer slow.deinit();
    defer owner.retire(&slow);
    var peer = try Paint.start(&owner, a, sibling);
    defer peer.deinit();
    defer owner.retire(&peer);
    var recent = try Paint.start(&owner, a, primary);
    defer recent.deinit();
    defer owner.retire(&recent);
    try t.expectEqualStrings("", owner.busy(primary));
    try owner.checkSlot(&recent, a, snapshot, &detail);
    owner.mergeSlot(&recent);
    owner.retire(&recent);
    try owner.checkSlot(&peer, a, snapshot, &detail);
    owner.mergeSlot(&peer);
    owner.retire(&peer);
    try t.expectError(error.StaleInput, owner.checkSlot(&slow, a, snapshot, &detail));
    try t.expectEqual(1, owner.contexts.items.len);
    const c = owner.contexts.items[0];
    try t.expect(c.owns(3, "") and c.owns(2, "peer"));
    try t.expectEqual(4, c.frame.?.baseline);
    var last = try Paint.start(&owner, a, sibling);
    defer last.deinit();
    defer owner.retire(&last);
    owner.cancelClient(sibling, "peer");
    try t.expectError(error.StaleInput, owner.checkSlot(&last, a, snapshot, &detail));
    try t.expect(c.owns(3, "") and !c.owns(2, "peer"));
}
