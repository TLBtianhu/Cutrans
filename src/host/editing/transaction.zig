//! Assemble a complete draft, validate the proposed graph and publish it once.
//! Direct edits and job outputs share the same per-target merge. The caller owns
//! the input snapshot, module set and any evidence collected while previewing.
const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const eq = j.eq;
const field = j.field;
const str = j.str;
const merge = @import("merge.zig");
const schema = @import("schema.zig");
const choices = @import("../registry/choices.zig");
const Modules = @import("../registry/modules.zig").Modules;
const env = @import("../environment/environments.zig");
const assets = @import("../environment/assets.zig");
const Store = @import("../environment/store.zig").Store;
const Snapshot = @import("../environment/snapshot.zig").Snapshot;
const jobs_api = @import("../execution/jobs.zig");
const eval = @import("../evaluation/evaluate.zig");
const Scope = eval.Scope;
const Graph = eval.Graph;

pub const Transaction = struct {
    io: std.Io,
    store: *Store,
    modules: *Modules,
    tracking: ?*@import("reads.zig").Reads,
    raw_out: ?*eval.media.Raw,
    render_cancel: ?*const std.atomic.Value(bool),

    pub fn apply(self: Transaction, a: A, op: S, args: V, basis: *const Snapshot, detail: *?S) !V {
        const store = self.store;
        const modules = self.modules;
        const snap = store.current();
        const revision = try field(snap, "revision");
        const rev = basis.revision();
        // Construct the entire proposed graph before checking cycles. This
        // permits reversing an edge in a single transaction without a gap.
        var draft = try j.copy(a, snap);
        var comps = try j.copy(a, try field(draft, "comps"));
        var result = j.empty;
        var edited: ?[]const i64 = null;
        var incoming = assets.Blobs{};
        defer incoming.release();
        if (eq(op, "asset.import") or eq(op, "asset.delete")) {
            if (rev != revision.integer) return error.StaleRevision;
            if (eq(op, "asset.import")) {
                result = try assets.importFile(self.io, a, store.a, &incoming, &draft, args);
            } else {
                result = try assets.remove(a, &draft, args);
                try env.unlink(a, &draft, try j.id(try field(args, "id")));
            }
        } else if (eq(op, "rename")) {
            if (rev != revision.integer) return error.StaleRevision;
            const id = try j.id(try field(args, "id"));
            var comp = try j.copy(a, try j.comp(a, snap, id));
            const title = try str(args, "title");
            if (title.len == 0) return error.EmptyTitle;
            try comp.object.put(a, "title", j.string(title));
            try comps.object.put(a, try j.key(a, id), comp);
        } else if (eq(op, "create") or eq(op, "create.plan")) {
            if (rev != revision.integer) return error.StaleRevision;
            const name = try str(args, "plugin");
            try modules.authoring(name);
            try modules.require(name);
            const m = modules.manifest(name) orelse return error.MissingPackage;
            const spec = try field(m, "schema");
            const plan = eq(op, "create.plan");
            const auto = j.get(args, "autoConnect") orelse V{ .bool = false };
            if (auto != .bool) return error.ExpectedBoolean;
            const wire = plan or auto.bool;
            if (!wire and j.get(args, "current") != null) return error.AutoConnectRequired;
            var input = j.get(args, "values");
            if (wire) {
                const current = if (j.get(args, "current")) |v| try j.id(v) else 0;
                if (current != 0) _ = try j.comp(a, snap, current);
                var lookup = choices.Lookup{ .snapshot = snap, .pinned = store.head, .modules = modules, .id = 0 };
                input = try choices.plan(a, &lookup, spec, input, current, detail);
                if (detail.* != null) return error.MissingConnection;
            }
            const id = try j.id(try field(snap, "next"));
            if (id >= 9007199254740991) return error.OutOfIds;
            var default_title = try str(m, "title");
            if (j.get(args, "rebind")) |link| {
                if (plan or input != null or j.get(args, "autoConnect") != null or j.get(args, "current") != null or
                    j.get(args, "revision") == null or link != .object or link.object.count() != 3) return error.InvalidEdit;
                const owner_id = try j.id(try field(link, "id"));
                const from = try j.id(try field(link, "from"));
                const path = try str(link, "path");
                const source = try j.comp(a, snap, from);
                if (!eq(try str(source, "plugin"), name)) return error.TargetMismatch;
                var owner = try j.copy(a, try j.comp(a, snap, owner_id));
                const declaration = modules.manifest(try str(owner, "plugin")) orelse return error.MissingPackage;
                const owner_schema = try field(declaration, "schema");
                _ = try @import("../navigation/locate.zig").reference(owner_schema, path, true);
                const prior = try field(owner, "values");
                if (try j.number(try merge.at(a, prior, path)) != from) return error.StaleReference;
                var changes = std.json.Array.init(a);
                try changes.append(try j.obj(a, .{ .op = j.string("replace"), .path = j.string(path), .value = j.int(id) }));
                // The entire source is copied, including every member key.
                // Verify both sides in the completed graph before publishing.
                try owner.object.put(a, "values", try schema.normalizeAt(a, owner_schema, try merge.patch(a, prior, .{ .array = changes }), null, detail));
                try comps.object.put(a, try j.key(a, owner_id), owner);
                input = try field(source, "values");
                default_title = try a.print("{s} 副本", .{try str(source, "title")});
            }
            const values = try schema.normalizeAt(a, spec, input, null, detail);
            const title = if (j.get(args, "title")) |v| try j.text(v) else default_title;
            const c = try j.obj(a, .{ .plugin = j.string(name), .id = j.int(id), .title = j.string(title), .values = values });
            try comps.object.put(a, try j.key(a, id), c);
            try draft.object.put(a, "next", j.int(id + 1));
            try result.object.put(a, "id", j.int(id));
        } else if (eq(op, "delete")) {
            if (rev != revision.integer) return error.StaleRevision;
            const id = try j.id(try field(args, "id"));
            if (!comps.object.orderedRemove(try j.key(a, id))) return error.MissingComposition;
            try env.unlink(a, &draft, id);
            try result.object.put(a, "id", j.int(id));
        } else if (eq(op, "batch") or eq(op, "patch") or eq(op, "preview") or eq(op, "write") or eq(op, "action")) {
            if (eq(op, "action") and rev != revision.integer) return error.StaleRevision;
            const is_batch = eq(op, "batch");
            const edits = if (is_batch) try j.list(try field(args, "edits")) else &[_]V{args};
            if (edits.len == 0) return error.EmptyBatch;
            edited = try edit(if (self.tracking) |r| Scope.tracking(r) else null, modules, a, if (eq(op, "preview")) "patch" else op, edits, basis, &comps, &draft, detail);
            if (!is_batch) try result.object.put(a, "id", j.int(try j.id(try field(args, "id"))));
        } else return error.UnknownOperation;
        try draft.object.put(a, "comps", comps);
        var graph = Graph{ .a = a, .modules = modules, .snapshot = draft, .pinned = store.head, .detail = detail };
        defer graph.deinit();
        const packages = if (edited) |ids| try graph.verifyEdit(snap, ids) else try graph.verifyChange(snap);
        try draft.object.put(a, "packages", packages);
        if (eq(op, "create.plan")) {
            const c = try j.comp(a, draft, try j.id(try field(result, "id")));
            return j.obj(a, .{ .plugin = try field(c, "plugin"), .values = try field(c, "values"), .revision = revision });
        }
        // Preview uses exactly the same validation and merge as a commit.
        // The draft, memo table and temporary plugin state die with this call.
        if (eq(op, "preview")) {
            graph.raw = self.raw_out;
            graph.checkpoints_disabled = true;
            graph.sharing = .off;
            const id = try j.id(try field(result, "id"));
            if (self.tracking) |r| {
                r.base = draft;
                graph.scope = Scope.tracking(r);
            }
            var sample = try graph.observation(id, j.get(args, "request") orelse j.empty);
            try sample.object.put(a, "preview", .{ .bool = true });
            return sample;
        }
        try store.commitBlobs(draft, &incoming);
        try result.object.put(a, "revision", try field(store.current(), "revision"));
        return result;
    }

    pub fn jobResult(self: Transaction, a: A, basis: *const Snapshot, id: i64, values: V, outputs: []const jobs_api.Output, op: S, args: V, detail: *?S) !V {
        const base = basis.value;
        const store = self.store;
        const modules = self.modules;
        const snap = store.current();
        const source = try j.comp(a, base, id);
        const manifest = modules.manifest(try str(source, "plugin")) orelse return error.MissingPackage;
        const spec = try field(manifest, "schema");
        var draft = try j.copy(a, snap);
        var ids: std.AutoHashMapUnmanaged(i64, i64) = .empty;
        var adopted = std.json.Array.init(a);
        for (outputs) |output| {
            const assigned = try assets.storeStaged(a, &draft, output.title, output.bytes, output.sha);
            try ids.put(a, output.id, assigned);
            try adopted.append(j.int(assigned));
        }
        const normalized = try schema.normalizeAt(a, spec, values, null, detail);
        for (try assets.references(a, spec, normalized)) |ref| {
            if (!ids.contains(ref) and j.get(try field(base, "assets"), try j.key(a, ref)) == null) return error.MissingAsset;
        }
        for (try schema.references(a, spec, normalized)) |ref| _ = try j.comp(a, base, ref.id);
        const final = try assets.remap(a, spec, normalized, &ids);
        var comps = try j.copy(a, try field(snap, "comps"));
        const item = try j.obj(a, .{ .id = j.int(id), .values = final });
        _ = try edit(null, modules, a, "write", &.{item}, basis, &comps, &draft, detail);
        try draft.object.put(a, "comps", comps);
        if (eq(op, "job.check")) return j.empty;
        var g = Graph{ .a = a, .snapshot = draft, .pinned = store.head, .modules = modules, .detail = detail };
        defer g.deinit();
        try draft.object.put(a, "packages", try g.verifyEdit(snap, &.{id}));
        if (eq(op, "job.snapshot")) return Snapshot.previewDraft(a, draft, snap);
        if (eq(op, "job.observe")) {
            g.checkpoints_disabled = true;
            g.sharing = .off;
            if (self.tracking) |r| {
                r.id = id;
                r.base = draft;
                g.scope = Scope.tracking(r);
            }
            g.raw = self.raw_out;
            g.cancel = self.render_cancel;
            const req = j.get(args, "request") orelse j.empty;
            if (j.get(args, "player")) |player| return g.play(id, req, try j.text(player));
            return g.observation(id, req);
        }
        var receipt = try j.obj(a, .{ .id = j.int(id), .revision = j.int(0), .createdAssets = V{ .array = adopted } });
        if (eq(op, "job.commit")) try store.commit(draft) else if (!eq(op, "job.check")) return error.UnknownOperation;
        receipt.object.getPtr("revision").?.* = try field(store.current(), "revision");
        return receipt;
    }

    // Each target has exactly one intent at the caller's revision. All patches
    // in a batch apply in order, even when edits of other targets intervene.
    // Only the final intent is merged with concurrent changes, once per target.
    const Intent = struct {
        original: V,
        raw: V,
        confirmed: merge.Confirmed = .empty,
    };

    fn edit(scope: ?Scope, modules: *Modules, a: A, op: S, edits: []const V, basis: *const Snapshot, comps: *V, draft: *V, detail: *?S) ![]const i64 {
        const base = basis.value;
        var intents: std.array_hash_map.Auto(i64, Intent) = .empty;
        for (edits) |item| {
            const id = try j.id(try field(item, "id"));
            const slot = try intents.getOrPut(a, id);
            const intent = slot.value_ptr;
            if (!slot.found_existing) {
                const old = try j.comp(a, base, id);
                intent.* = .{ .original = old, .raw = try field(old, "values") };
            }
            if (j.get(item, "plugin")) |p| {
                if (!eq(try str(intent.original, "plugin"), try j.text(p))) return error.TargetMismatch;
            }
            if (eq(op, "action")) {
                var g = Graph{ .a = a, .modules = modules, .snapshot = base, .pinned = basis, .detail = detail };
                defer g.deinit();
                g.draft = draft;
                g.scope = scope;
                intent.raw = try g.action(intent.original, try str(item, "name"), j.get(item, "args") orelse j.empty, j.get(item, "request") orelse j.empty);
                continue;
            }
            const values = j.get(item, "values");
            const patches = j.get(item, "patches");
            if ((values == null) == (patches == null) or
                (eq(op, "write") and values == null) or
                (eq(op, "patch") and patches == null)) return error.InvalidEdit;
            if (values) |v| {
                intent.raw = v;
                intent.confirmed = .empty;
            } else intent.raw = try merge.patchConfirmed(a, intent.raw, patches.?, &intent.confirmed);
        }
        for (intents.keys(), intents.values()) |id, *intent| {
            const key = try j.key(a, id);
            const latest = j.get(comps.*, key) orelse return error.MissingComposition;
            const m = modules.manifest(try str(intent.original, "plugin")) orelse return error.MissingPackage;
            const spec = try field(m, "schema");
            const input = try field(intent.original, "values");
            const proposed = schema.normalizeEditAt(a, spec, intent.raw, input, detail) catch |err| {
                if (edits.len > 1) if (detail.*) |why| {
                    detail.* = a.print("#{d} {s}", .{ id, why }) catch why;
                };
                return err;
            };
            try merge.requireRebindWithPath(a, spec, input, proposed, &intent.confirmed, detail);
            const merged = try merge.mergeWithPath(a, spec, input, proposed, try field(latest, "values"), detail);
            var out = try j.copy(a, latest);
            try out.object.put(a, "values", merged);
            try comps.object.put(a, key, out);
        }
        return intents.keys();
    }
};
