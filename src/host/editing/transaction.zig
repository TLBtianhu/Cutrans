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
const origins = @import("origins.zig");
const schema = @import("schema.zig");
const declaration = @import("../validator/schema.zig");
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
        var binding: origins.Edits = .empty;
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
                const owner_manifest = modules.manifest(try str(owner, "plugin")) orelse return error.MissingPackage;
                const owner_schema = try field(owner_manifest, "schema");
                _ = try @import("../navigation/locate.zig").reference(owner_schema, path, true);
                const prior = try field(owner, "values");
                if (try j.number(try merge.at(a, prior, path)) != from) return error.StaleReference;
                var changes = std.json.Array.init(a);
                try changes.append(try j.obj(a, .{ .op = j.string("replace"), .path = j.string(path), .value = j.int(id) }));
                // The entire source is copied, including every member key.
                // Verify both sides in the completed graph before publishing.
                try owner.object.put(a, "values", try schema.normalizeAt(a, owner_schema, try merge.patch(a, prior, .{ .array = changes }), null, detail));
                try comps.object.put(a, try j.key(a, owner_id), owner);
                try binding.put(a, owner_id, .{ .values = try field(owner, "values") });
                input = try field(source, "values");
                default_title = try a.print("{s} 副本", .{try str(source, "title")});
            }
            const values = try schema.normalizeAt(a, spec, input, null, detail);
            const title = if (j.get(args, "title")) |v| try j.text(v) else default_title;
            const c = try j.obj(a, .{ .plugin = j.string(name), .id = j.int(id), .title = j.string(title), .values = values });
            try comps.object.put(a, try j.key(a, id), c);
            try binding.put(a, id, .{ .values = values });
            try draft.object.put(a, "next", j.int(id + 1));
            try result.object.put(a, "id", j.int(id));
        } else if (eq(op, "delete")) {
            if (rev != revision.integer) return error.StaleRevision;
            const id = try j.id(try field(args, "id"));
            if (!comps.object.orderedRemove(try j.key(a, id))) return error.MissingComposition;
            try env.unlink(a, &draft, id);
            try result.object.put(a, "id", j.int(id));
        } else if (eq(op, "transaction")) {
            result = try self.structure(a, args, basis.value, &draft, &comps, &binding, detail);
        } else if (eq(op, "batch") or eq(op, "patch") or eq(op, "preview") or eq(op, "write") or eq(op, "action")) {
            if (eq(op, "action") and rev != revision.integer) return error.StaleRevision;
            const is_batch = eq(op, "batch");
            const edits = if (is_batch) try j.list(try field(args, "edits")) else &[_]V{args};
            if (edits.len == 0) return error.EmptyBatch;
            edited = try edit(if (self.tracking) |r| Scope.tracking(r) else null, modules, a, if (eq(op, "preview")) "patch" else op, edits, basis, &comps, &draft, &binding, detail);
            if (!is_batch) try result.object.put(a, "id", j.int(try j.id(try field(args, "id"))));
        } else return error.UnknownOperation;
        try draft.object.put(a, "comps", comps);
        var graph = Graph{ .a = a, .modules = modules, .snapshot = draft, .pinned = store.head, .detail = detail };
        defer graph.deinit();
        const packages = if (edited) |ids| try graph.verifyEdit(snap, ids) else try graph.verifyChange(snap);
        try draft.object.put(a, "packages", packages);
        try origins.check(a, modules, basis.value, snap, draft, &binding, detail);
        if (eq(op, "create.plan")) {
            const c = try j.comp(a, draft, try j.id(try field(result, "id")));
            return j.obj(a, .{ .plugin = try field(c, "plugin"), .values = try field(c, "values"), .revision = revision });
        }
        // Preview uses exactly the same validation and merge as a commit.
        // The draft, memo table and temporary plugin state die with this call.
        if (eq(op, "preview")) return @import("impact.zig").preview(self, &graph, args, snap);
        if (eq(op, "transaction") and (try field(result, "preview")).bool) {
            try @import("../environment/snapshot.zig").validate(draft);
            try @import("../documents.zig").checkChanges(draft, 0, snap);
            if (j.get(args, "target") != null) {
                var query = try j.copy(a, args);
                try query.object.put(a, "compare", .{ .bool = true });
                try result.object.put(a, "sample", try @import("impact.zig").preview(self, &graph, query, snap));
            }
            return result;
        }
        try store.commitVerified(draft, &incoming, modules);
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
        var binding: origins.Edits = .empty;
        _ = try edit(null, modules, a, "write", &.{item}, basis, &comps, &draft, &binding, detail);
        try draft.object.put(a, "comps", comps);
        if (eq(op, "job.check")) {
            try origins.check(a, modules, basis.value, snap, draft, &binding, detail);
            return j.empty;
        }
        var g = Graph{ .a = a, .snapshot = draft, .pinned = store.head, .modules = modules, .detail = detail };
        defer g.deinit();
        try draft.object.put(a, "packages", try g.verifyEdit(snap, &.{id}));
        try origins.check(a, modules, basis.value, snap, draft, &binding, detail);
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
        if (!eq(op, "job.commit")) return error.UnknownOperation;
        try store.commitVerified(draft, null, modules);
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
        created: bool = false,
        copied_from: ?i64 = null,
    };
    const Intents = std.array_hash_map.Auto(i64, Intent);

    fn target(a: A, intents: *Intents, base: V, id: i64) !*Intent {
        const slot = try intents.getOrPut(a, id);
        if (!slot.found_existing) {
            const old = try j.comp(a, base, id);
            slot.value_ptr.* = .{ .original = old, .raw = try field(old, "values") };
        }
        return slot.value_ptr;
    }

    fn edit(scope: ?Scope, modules: *Modules, a: A, op: S, edits: []const V, basis: *const Snapshot, comps: *V, draft: *V, binding: *origins.Edits, detail: *?S) ![]const i64 {
        const base = basis.value;
        var intents: Intents = .empty;
        for (edits) |item| {
            const id = try j.id(try field(item, "id"));
            const intent = try target(a, &intents, base, id);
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
        try assemble(a, modules, &intents, comps, binding, detail, null);
        return intents.keys();
    }

    fn assemble(a: A, modules: *Modules, intents: *Intents, comps: *V, binding: *origins.Edits, detail: *?S, plan: ?*const Plan) !void {
        for (intents.keys(), intents.values()) |id, *intent| {
            errdefer {
                const why = detail.* orelse "";
                detail.* = a.print("#{d} {s}", .{ id, why }) catch why;
            }
            const key = try j.key(a, id);
            const latest = if (intent.created) intent.original else j.get(comps.*, key) orelse return error.MissingComposition;
            const m = modules.manifest(try str(intent.original, "plugin")) orelse return error.MissingPackage;
            const spec = try field(m, "schema");
            const raw = if (plan) |p| (try p.resolve(spec, intent.raw)) orelse intent.raw else intent.raw;
            const input = j.get(intent.original, "values");
            const proposed = if (input) |prior|
                try schema.normalizeEditAt(a, spec, raw, prior, detail)
            else
                try schema.normalizeAt(a, spec, raw, null, detail);
            if (input) |prior| try merge.requireRebindWithPath(a, spec, prior, proposed, &intent.confirmed, detail);
            try binding.put(a, id, .{ .values = proposed, .confirmed = intent.confirmed, .copied_from = intent.copied_from });
            const merged = if (intent.created) proposed else try merge.mergeWithPath(a, spec, input.?, proposed, try field(latest, "values"), detail);
            var out = try j.copy(a, latest);
            try out.object.put(a, "values", merged);
            try comps.object.put(a, key, out);
        }
    }

    fn only(record: V, names: []const S) !void {
        if (record != .object) return error.ExpectedObject;
        outer: for (record.object.keys()) |k| {
            for (names) |name| if (eq(name, k)) continue :outer;
            return error.UnknownField;
        }
    }

    // A transaction allocates tentative numbers in its private snapshot.
    // A numeric reference must have existed at the caller's revision. A name
    // can only designate a new composition in this same candidate.
    const Plan = struct {
        a: A,
        modules: *Modules,
        base: V,
        current: V,
        next: i64,
        names: V = j.empty,
        intents: Intents = .empty,

        fn existing(self: *const Plan, v: V) !i64 {
            const id = try j.id(v);
            _ = try j.comp(self.a, self.base, id);
            return id;
        }

        fn lookup(self: *const Plan, value: V) !i64 {
            if (value != .string) return self.existing(value);
            return j.id(j.get(self.names, value.string) orelse return error.UnknownAlias);
        }

        fn create(self: *Plan, step: V, copy: bool) !void {
            const a = self.a;
            try only(step, if (copy) &.{ "op", "as", "from", "title" } else &.{ "op", "as", "plugin", "title", "values" });
            const alias = try str(step, "as");
            if (alias.len == 0 or alias.len > 64 or std.ascii.isDigit(alias[0])) return error.InvalidAlias;
            for (alias) |c| if (!std.ascii.isAlphanumeric(c) and c != '_') return error.InvalidAlias;
            if (j.get(self.names, alias) != null) return error.DuplicateAlias;
            const id = self.next;
            if (id >= 9007199254740991) return error.OutOfIds;
            self.next += 1;
            try self.names.object.put(a, alias, j.int(id));
            const from = if (copy) try j.id(try field(step, "from")) else null;
            const source = if (from) |n| try j.comp(a, self.base, n) else null;
            if (from) |n| {
                // Copy reads all values and metadata, independent of which
                // individual fields are changed later in the new branch.
                if (!merge.equal(source.?, try j.comp(a, self.current, n))) return error.StaleInput;
            }
            const plugin = try str(source orelse step, "plugin");
            try self.modules.authoring(plugin);
            try self.modules.require(plugin);
            const manifest = self.modules.manifest(plugin) orelse return error.MissingPackage;
            const title = if (j.get(step, "title")) |t| try j.text(t) else if (source) |s| try a.print("{s} 副本", .{try str(s, "title")}) else try str(manifest, "title");
            if (title.len == 0) return error.EmptyTitle;
            var comp = try j.obj(a, .{ .plugin = j.string(plugin), .id = j.int(id), .title = j.string(title) });
            const raw = if (source) |s|
                try field(s, "values")
            else
                j.get(step, "values") orelse j.get(try field(manifest, "schema"), "default") orelse j.empty;
            if (raw != .object) return error.ExpectedObject;
            if (copy) try comp.object.put(a, "values", raw);
            try self.intents.put(a, id, .{ .original = comp, .raw = raw, .created = true, .copied_from = from });
        }

        fn apply(self: *Plan, step: V) !void {
            const a = self.a;
            const op = try str(step, "op");
            if (eq(op, "create") or eq(op, "copy")) return self.create(step, eq(op, "copy"));
            if (!eq(op, "rebind") and !eq(op, "patch")) return error.InvalidEdit;
            const id = try self.lookup(try field(step, "id"));
            const intent = try target(a, &self.intents, self.base, id);
            if (eq(op, "patch")) {
                try only(step, &.{ "op", "id", "patches" });
                const patches = try field(step, "patches");
                for (try j.list(patches)) |change| try only(change, &.{ "op", "path", "value" });
                intent.raw = try merge.patchConfirmed(a, intent.raw, patches, &intent.confirmed);
                return;
            }
            try only(step, &.{ "op", "id", "path", "from", "to" });
            const from = try self.existing(try field(step, "from"));
            const to = try field(step, "to");
            _ = try self.lookup(to);
            const path = try str(step, "path");
            const m = self.modules.manifest(try str(intent.original, "plugin")) orelse return error.MissingPackage;
            _ = try @import("../navigation/locate.zig").reference(try field(m, "schema"), path, true);
            if (try j.number(try merge.at(a, intent.raw, path)) != from) return error.StaleReference;
            if (!intent.created and !merge.equal(try field(self.base, "revision"), try field(self.current, "revision"))) {
                // The caller may have inserted a row or changed this very
                // edge in an earlier step. Compare committed snapshots here,
                // separately from the precondition on the evolving draft.
                const now = try field(try j.comp(a, self.current, id), "values");
                const old = try field(intent.original, "values");
                if (!merge.equal(try self.atOrAbsent(old, path), try self.atOrAbsent(now, path))) return error.StaleReference;
            }
            const value = if (to == .string) try j.obj(a, .{ .@"$ref" = to }) else to;
            var changes = std.json.Array.init(a);
            try changes.append(try j.obj(a, .{ .op = j.string("replace"), .path = j.string(path), .value = value }));
            intent.raw = try merge.patch(a, intent.raw, .{ .array = changes });
        }

        fn atOrAbsent(self: *const Plan, values: V, path: S) !V {
            return merge.at(self.a, values, path) catch |err| switch (err) {
                error.PathNotFound => .null,
                else => return err,
            };
        }

        // Resolve symbols through the declared shape, never by guessing
        // from a string, an integer or the spelling of a business field.
        // Return null to preserve unchanged branches of the pinned snapshot.
        fn resolve(self: *const Plan, spec: V, raw: V) anyerror!?V {
            const a = self.a;
            switch (try declaration.kind(spec)) {
                .ref => {
                    if (j.get(raw, "$ref")) |name| {
                        if (raw.object.count() != 1 or name != .string) return error.InvalidAlias;
                        return j.int(try self.lookup(name));
                    }
                    if ((try j.number(raw)) != 0) _ = try self.existing(raw);
                },
                .asset => {
                    const id = try j.number(raw);
                    if (id != 0 and j.get(try field(self.base, "assets"), try j.key(a, id)) == null) return error.MissingAsset;
                },
                .object => if (raw == .object) {
                    const fields = try field(spec, "fields");
                    var out: ?V = null;
                    for (fields.object.keys(), fields.object.values()) |name, child| {
                        if (!schema.containsKind(child, .ref) and !schema.containsKind(child, .asset)) continue;
                        // Check omitted fields too. A numeric reference in a
                        // default must never capture a provisional number.
                        const value = j.get(raw, name) orelse j.get(child, "default") orelse
                            if (j.get(child, "fields") != null) j.empty else continue;
                        if (try self.resolve(child, value)) |resolved| {
                            if (out == null) out = try j.copy(a, raw);
                            try out.?.object.put(a, name, resolved);
                        }
                    }
                    return out;
                },
                .array => if (raw == .array) {
                    const child = try field(spec, "items");
                    var out: ?V = null;
                    for (raw.array.items, 0..) |v, i| {
                        const resolved = try self.resolve(child, v) orelse continue;
                        if (out == null) {
                            var list = try std.json.Array.initCapacity(a, raw.array.items.len);
                            list.appendSliceAssumeCapacity(raw.array.items);
                            out = .{ .array = list };
                        }
                        out.?.array.items[i] = resolved;
                    }
                    return out;
                },
                else => {},
            }
            return null;
        }
    };

    fn structure(self: Transaction, a: A, args: V, base: V, draft: *V, comps: *V, binding: *origins.Edits, detail: *?S) !V {
        try only(args, &.{ "space", "revision", "steps", "preview", "_client", "request", "stats", "target", "includeBefore" });
        _ = try field(args, "revision");
        const preview = try declaration.flag(args, "preview");
        if (j.get(args, "target")) |sample_id| {
            if (!preview) return error.PreviewRequired;
            _ = try j.comp(a, self.store.current(), try j.id(sample_id));
        } else for ([_]S{ "request", "stats", "includeBefore" }) |key| {
            if (j.get(args, key) != null) return error.TargetRequired;
        }
        const steps = try j.list(try field(args, "steps"));
        if (steps.len == 0) return error.EmptyBatch;
        var plan = Plan{ .a = a, .modules = self.modules, .base = base, .current = self.store.current(), .next = try j.id(try field(draft.*, "next")) };
        for (steps, 0..) |step, index| {
            errdefer detail.* = a.print("/steps/{d} {s}", .{ index, j.str(step, "path") catch "" }) catch null;
            try plan.apply(step);
        }
        try assemble(a, self.modules, &plan.intents, comps, binding, detail, &plan);
        try draft.object.put(a, "next", j.int(plan.next));
        var edits = try std.json.Array.initCapacity(a, plan.intents.count());
        for (plan.intents.keys()) |id| edits.appendAssumeCapacity(try field(comps.*, try j.key(a, id)));
        return j.obj(a, .{ .preview = V{ .bool = preview }, .revision = try field(draft.*, "revision"), .ids = plan.names, .edits = V{ .array = edits } });
    }
};
