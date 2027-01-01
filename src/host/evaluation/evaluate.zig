// A graph borrows one immutable snapshot. All results, plugin resources and
// disposable instance state belong to this evaluation, including nested reads.
const std = @import("std");
const Schema = @import("../editing/schema.zig");
const format_rules = @import("../validator/manifest.zig");
pub const Cache = @import("../execution/bridge_pool.zig").Cache;
pub const Bridge = @import("../execution/bridge.zig");
pub const media = @import("../delivery/media.zig");
const Catalog = @import("../registry/catalog.zig");
const Assets = @import("../environment/assets.zig");
const Links = @import("../editing/link_index.zig");
const Reads = @import("../editing/reads.zig");
const Modules = @import("../registry/modules.zig").Modules;
const capabilities = @import("../registry/capabilities.zig");
const Selection = @import("../execution/bridge/leases.zig").Selection;
const Lane = @import("../playback/warm.zig").Lane;
const merge = @import("../editing/merge.zig");
const Results = @import("projection_cache.zig");
const j = @import("../values.zig");
const A = j.A;
const V = j.V;
const S = j.S;

/// The owner of an operation retains its evidence and staged outputs.
/// No callback may change the graph's committed snapshot.
pub const Scope = struct {
    user: *anyopaque,
    store: ?*const fn (*anyopaque, S, S) anyerror!i64 = null,
    output: ?*@import("../execution/output.zig").Files = null,
    progress: ?*const fn (*anyopaque, f64, S) anyerror!bool = null,
    reads: ?*Reads.Reads = null,
    background: bool = false,
    stopped: ?*const fn (*anyopaque) bool = null,

    /// A plain foreground operation records the same evidence as a job,
    /// without attaching a job ID or borrowing any shared session state.
    pub fn tracking(reads: *Reads.Reads) Scope {
        return .{ .user = reads, .reads = reads };
    }
};

pub const Graph = struct {
    access: Bridge.Access = .single,
    a: A,
    modules: *Modules,
    snapshot: V,
    // The caller holds this revision through deinit. A draft may only
    // reuse its indexes for arrays with identical immutable storage.
    pinned: ?*const @import("../environment/store.zig").Snapshot = null,
    detail: *?S,
    // A caller validating stored documents can format the same error with
    // its own filename. In-memory edits only have a composition number.
    invalid_document: ?*i64 = null,
    scope: ?Scope = null,
    draft: ?*V = null,
    appearance: ?S = null,
    checkpoints_disabled: bool = false,
    checkpoints: @import("../playback/checkpoints.zig").Batch = .{},
    raw: ?*media.Raw = null,
    // Only streaming clients that consume before deinit may borrow.
    borrow_raw: bool = false,
    cancel: ?*const std.atomic.Value(bool) = null,
    /// States kept between evaluations of the same space, with evidence.
    warm: ?*Lane = null,
    sharing: enum { all, upstream, off } = .all,
    pool: Bridge.Pool = .{},
    files: @import("../registry/modules.zig").OpenFiles = .{},
    memo: std.AutoHashMapUnmanaged(Bucket, std.ArrayList(Sample)) = .empty,
    // Even a cold graph can execute the same stateful node more than
    // once at different times. A memo hit has no state of its own.
    state_inputs: std.AutoHashMapUnmanaged(i64, Reads.Inputs) = .empty,
    borrowed_assets: std.AutoHashMapUnmanaged(i64, S) = .empty,
    trace: ?*Trace = null,

    /// Optional, operation-local diagnostics. Never feed these back into a
    /// plugin request or a memo key. Byte counts measure payloads, not heap.
    const Trace = struct {
        renders: i64 = 0,
        hits: i64 = 0,
        bytes: i64 = 0,
        samples: std.json.Array,
        checkpoints: @import("../playback/checkpoints.zig").Log,

        fn size(pool: *const Bridge.Pool, v: V) i64 {
            var count: i64 = 0;
            switch (v) {
                .object => |o| for (o.values()) |item| {
                    count +|= size(pool, item);
                },
                .array => |items| for (items.items) |item| {
                    count +|= size(pool, item);
                },
                .number_string => if (pool.data(v)) |b| return @intCast(b.len),
                else => {},
            }
            return count;
        }

        fn record(t: *Trace, g: *Graph, id: i64, depth: usize, request: V, result: V, hit: bool) !void {
            const amount = if (hit) 0 else size(&g.pool, result);
            if (hit) t.hits += 1 else t.renders += 1;
            t.bytes +|= amount;
            if (t.samples.items.len < 128) try t.samples.append(try j.obj(g.a, .{
                .id = j.int(id),
                .depth = j.int(@intCast(depth)),
                .request = request,
                .memoHit = V{ .bool = hit },
                .bytes = j.int(amount),
            }));
        }
    };

    pub fn measure(self: *Graph, args: V) !void {
        const enabled = j.get(args, "stats") orelse return;
        if (enabled != .bool) return error.ExpectedBoolean;
        if (enabled.bool) {
            const t = try self.a.create(Trace);
            t.* = .{ .samples = std.json.Array.init(self.a), .checkpoints = .{ .events = std.json.Array.init(self.a) } };
            self.trace = t;
        }
    }

    // Bucket by normalized request, then verify equality on every hit. Numeric
    // encodings and map order must agree with merge.equal. Collisions only cost
    // an extra comparison and never change the returned sample.
    const Bucket = struct { id: i64, parameters: u64 };
    fn parameterHash(v: V) u64 {
        const mix = std.hash.Wyhash.hash;
        return switch (v) {
            .integer => |n| parameterHash(.{ .float = @floatFromInt(n) }),
            .float => |x| @bitCast(if (x == 0) @as(f64, 0) else x),
            .bool => |b| @intFromBool(b),
            .null => 0,
            .string, .number_string => |str| mix(0, str),
            .array => |array| blk: {
                var hash: u64 = 0;
                for (array.items) |item| hash = hash *% 0x9e3779b97f4a7c15 +% parameterHash(item);
                break :blk hash;
            },
            .object => |obj| blk: {
                var hash: u64 = 0;
                for (obj.keys(), obj.values()) |k, item| hash +%= mix(parameterHash(item), k);
                break :blk hash;
            },
        };
    }

    pub fn accepts(self: *Graph, id: i64, field_name: S) !bool {
        const c = try j.comp(self.a, self.snapshot, id);
        const fmt = self.modules.format(try self.formatFor(c)) orelse return error.MissingFormat;
        const spec = j.get(fmt, "request") orelse return false;
        return j.get(try j.field(spec, "fields"), field_name) != null;
    }
    const Sample = struct { request: V, result: V, inputs: Reads.Inputs };

    /// Must precede teardown of both the allocator and the loaded modules.
    pub fn deinit(self: *Graph) void {
        self.checkpoints.finish(null);
        self.pool.deinit();
        self.files.deinit();
    }

    // Preserve the plugin's own error text and the package/entry that raised
    // it, including for a producer reached through a nested read.
    fn diagnose(self: *Graph, package: S, entry: S) void {
        const message = self.detail.* orelse self.modules.diagnostic;
        self.detail.* = self.a.print("{s} {s} {s}", .{ package, entry, message }) catch return;
    }

    fn invalid(self: *Graph, c: V) void {
        const id = j.id(j.get(c, "id") orelse return) catch return;
        if (self.invalid_document) |out| {
            out.* = id;
        } else {
            self.detail.* = self.a.print("#{d} {s}", .{ id, self.detail.* orelse self.modules.diagnostic }) catch return;
        }
    }

    fn declaration(self: *Graph, c: V) !V {
        return self.modules.manifest(try j.str(c, "plugin")) orelse error.MissingPackage;
    }
    fn formatFor(self: *Graph, c: V) !S {
        return j.str(try self.declaration(c), "projection");
    }
    fn transportFor(self: *Graph, c: V) !S {
        const spec = self.modules.format(try self.formatFor(c)) orelse return error.MissingFormat;
        return if (j.get(spec, "present")) |p| j.text(p) else "opaque";
    }
    // Only selected objects pin the provider and its dependency closure.
    fn includeResources(self: *Graph, pins: *V, spec: V, values: V) !void {
        for (try Schema.resources(self.a, spec, values)) |r| {
            _ = r.resolve(self.modules) catch |err| {
                self.detail.* = try self.a.print("{s}/{s} ({s})", .{ r.package, r.key, r.format });
                return err;
            };
            try self.modules.include(self.a, pins, r.package, 0);
        }
    }
    pub fn verify(self: *Graph) !V {
        return self.verifyGraph(null);
    }

    /// Only a verified base from this space may supply local proofs. The
    /// space pins all of its code dependencies for the lifetime of that base.
    /// A fresh open or import instead uses verify(), including for hand edits.
    pub fn verifyChange(self: *Graph, previous: V) !V {
        return self.verifyGraph(try j.field(previous, "comps"));
    }

    fn verifyGraph(self: *Graph, previous: ?V) !V {
        var pack = j.empty;
        var marks: std.AutoHashMapUnmanaged(i64, Mark) = .empty;
        const comps = try j.field(self.snapshot, "comps");
        if (comps != .object) return error.ExpectedCompositions;
        var changed: std.ArrayList(V) = .empty;
        for (comps.object.keys(), comps.object.values()) |key, c| {
            errdefer self.invalid(c);
            const name = try j.str(c, "plugin");
            try self.modules.include(self.a, &pack, name, 0);
            const old = if (previous) |base| j.get(base, key) else null;
            if (old == null or !try sameLogic(old.?, c)) {
                try self.verifyLocal(c, null);
                try changed.append(self.a, c);
            }
            try self.includeResources(&pack, try j.field(try self.declaration(c), "schema"), try j.field(c, "values"));
        }
        for (comps.object.values()) |c| try self.walk(&marks, c, 0);
        // Even a very slow validator never runs for an unrelated target,
        // or for a proposal the host can already reject as inconsistent.
        for (changed.items) |c| try self.validate(c, previous != null);
        return pack;
    }

    fn sameLogic(before: V, after: V) !bool {
        if (!j.eq(try j.str(before, "plugin"), try j.str(after, "plugin"))) return false;
        const old = try j.field(before, "values");
        const new = try j.field(after, "values");
        if (old == .object and new == .object and old.object.values().ptr == new.object.values().ptr) return true;
        return merge.equal(old, new);
    }

    const Mark = enum { visiting, complete };
    fn walk(self: *Graph, marks: *std.AutoHashMapUnmanaged(i64, Mark), c: V, depth: usize) anyerror!void {
        const n = try j.id(try j.field(c, "id"));
        if (marks.get(n)) |m| {
            if (m == .visiting) return error.ReferenceCycle;
            return;
        }
        if (depth > 256) return error.ReferenceDepth;
        try marks.put(self.a, n, .visiting);
        const schema = try self.verifyConnections(c);
        const values = try j.field(c, "values");
        for (try Schema.references(self.a, schema, values)) |ref| {
            self.walk(marks, try j.comp(self.a, self.snapshot, ref.id), depth + 1) catch |err| {
                if (self.detail.* == null and (err == error.ReferenceCycle or err == error.ReferenceDepth)) {
                    self.detail.* = Schema.describeReference(self.a, schema, values, n, ref.id) catch "/";
                    self.invalid(c);
                }
                return err;
            };
        }
        marks.getPtr(n).?.* = .complete;
    }

    // Only for edits of existing values. The committed snapshot was verified,
    // and a composition cannot change its plugin or projection through an edit.
    // Unchanged edges cannot create a cycle. Unchanged published keys cannot
    // invalidate someone else's member. All other validation is local to the
    // changed compositions: even ct_validate cannot read another composition.
    pub fn verifyEdit(self: *Graph, previous: V, ids: []const i64) !V {
        var changed: std.ArrayList(V) = .empty;
        for (ids) |id| {
            const before = try j.comp(self.a, previous, id);
            const after = try j.comp(self.a, self.snapshot, id);
            if (try sameLogic(before, after)) continue;
            try changed.append(self.a, after);
            const m = try self.declaration(after);
            const spec = try j.field(m, "schema");
            const old = try j.field(before, "values");
            const new = try j.field(after, "values");
            const old_resources = try Schema.resources(self.a, spec, old);
            const new_resources = try Schema.resources(self.a, spec, new);
            if (old_resources.len != new_resources.len) return self.verifyChange(previous);
            for (old_resources, new_resources) |left, right| {
                if (!j.eq(left.package, right.package) or !j.eq(left.key, right.key)) return self.verifyChange(previous);
            }
            const l = try Schema.references(self.a, spec, old);
            const r = try Schema.references(self.a, spec, new);
            if (l.len != r.len) return self.verifyChange(previous);
            for (l, r) |left, right| if (left.id != right.id) return self.verifyChange(previous);
            if (j.get(m, "publish")) |published| {
                for (published.object.values()) |entry| {
                    // The list of nonzero edges above can remain identical
                    // when two optional slots move around a required ref.
                    if (j.get(entry, "source")) |path| {
                        const field = (try j.text(path))[1..];
                        if (!merge.equal(try j.field(old, field), try j.field(new, field))) return self.verifyChange(previous);
                        continue;
                    }
                    const name = (try j.str(entry, "path"))[1..];
                    const original = try j.list(try j.field(old, name));
                    const proposed = try j.list(try j.field(new, name));
                    if (original.len != proposed.len) return self.verifyChange(previous);
                    for (original, proposed) |x, y| {
                        if (!j.eq(try j.str(x, "$id"), try j.str(y, "$id"))) return self.verifyChange(previous);
                    }
                }
            }
        }
        for (changed.items) |c| {
            const before = try j.comp(self.a, previous, try j.id(try j.field(c, "id")));
            const verified = if (j.eq(try j.str(before, "plugin"), try j.str(c, "plugin"))) try j.field(before, "values") else null;
            self.verifyLocal(c, verified) catch |err| {
                self.invalid(c);
                return err;
            };
            _ = try self.verifyConnections(c);
        }
        for (changed.items) |c| try self.validate(c, true);
        return j.field(previous, "packages");
    }

    fn verifyLocal(self: *Graph, c: V, previous: ?V) !void {
        const m = try self.declaration(c);
        const schema = try j.field(m, "schema");
        const values = try j.field(c, "values");
        const normalized = if (previous) |old|
            try Schema.normalizeEditAt(self.a, schema, values, old, self.detail)
        else
            try Schema.normalizeAt(self.a, schema, values, null, self.detail);
        if (!merge.equal(values, normalized)) {
            self.detail.* = Schema.incompletePath(self.a, values, normalized);
            return error.IncompleteValues;
        }
        try Schema.verifyTrees(self.a, m, values, self.detail);
    }

    fn verifyConnections(self: *Graph, c: V) !V {
        errdefer self.invalid(c);
        const schema = try j.field(try self.declaration(c), "schema");
        const values = try j.field(c, "values");
        try Schema.verifyLinksAt(self.a, schema, values, values, self.snapshot, self.modules, self.detail);
        return schema;
    }

    fn validate(self: *Graph, c: V, reuse: bool) !void {
        errdefer self.invalid(c);
        const name = try j.str(c, "plugin");
        const fnptr = try self.modules.optional(name, "ct_validate") orelse return;
        // The validator observes the *merged candidate*, never the original
        // action's base. Its reads cannot create conflicts for that action.
        var inputs = Reads.Reads{
            .a = self.a,
            .id = try j.id(try j.field(c, "id")),
            .base = self.snapshot,
            .pinned = self.pinned,
            .modules = self.modules,
        };
        if (reuse) {
            if (self.modules.validation) |cache| if (cache.accepts(name, &inputs)) return;
        }
        const saved = self.scope;
        self.scope = Scope.tracking(&inputs);
        defer self.scope = saved;
        var edge = Edge{ .graph = self, .package = name, .c = c };
        errdefer self.diagnose(name, "ct_validate");
        const values = try j.field(c, "values");
        _ = try Bridge.invoke(self.a, edge.context(), fnptr, "ct_validate", values, j.empty, null, j.empty);
        if (self.modules.validation) |cache| cache.remember(name, &inputs);
    }

    fn recorder(self: *const Graph) ?*Reads.Reads {
        return if (self.scope) |scope| scope.reads else null;
    }

    fn stamp(self: *const Graph) ?*Reads.Stamp {
        return if (self.raw) |out| out.stamp else null;
    }

    // This history is optional even for an exact read. A staged point
    // cannot survive a draft, a cancellation or a non-repeatable source.
    fn history(self: *Graph) ?*Results.Cache {
        if (self.historyBlocked() != null) return null;
        return self.modules.results;
    }

    fn historyBlocked(self: *Graph) ?@import("../playback/checkpoints.zig").Log.Reason {
        if (self.checkpoints_disabled) return .disabled;
        if (self.draft != null) return .draft;
        if (self.pool.ephemeral) return .ephemeral;
        if (self.cancel) |flag| if (flag.load(.acquire)) return .cancelled;
        if (self.scope) |scope| if (scope.background) return .background;
        if (self.modules.results == null) return .disabled;
        return null;
    }

    fn publishHistory(self: *Graph) void {
        if (self.checkpoints.points.items.len != 0) self.checkpoints.finish(self.history());
        if (self.stamp()) |s| s.publish(self.snapshot, self.recorder(), null);
    }

    fn recordPackage(self: *Graph, name: S) !void {
        if (self.recorder()) |reads| try reads.package(name);
    }

    fn recordOwner(self: *Graph, id: i64) !void {
        if (self.recorder()) |reads| try reads.owner(id);
    }

    // An Edge is the authority of a single plugin invocation. The package
    // supplying the code determines symbols. The target's logic determines
    // upstreams, local rows and assets even for a third-party editor.
    const Edge = struct {
        graph: *Graph,
        package: S,
        c: V = .null,
        schema: V = .null,
        request: V = .null,
        depth: usize = 0,
        target_digest: S = "",
        refs: Links.Refs = .{},
        args_refs: []const Schema.Ref = &.{},
        assets: Links.Assets = .{},
        args_assets: []const i64 = &.{},
        args_resources: []const Schema.Resource = &.{},
        selected: ?Selection = null,
        editing: bool = false,
        chunk: ?*std.heap.ArenaAllocator = null,
        state_key: ?S = null,
        flight: Results.Flight = .{},

        fn waiting(ptr: *anyopaque) void {
            const e: *Edge = @ptrCast(@alignCast(ptr));
            const g = e.graph;
            e.flight.announce(g.recorder().?, g.stamp(), !g.pool.ephemeral);
        }

        fn forTarget(g: *Graph, c: V, request: V, package: S, editing: bool) !Edge {
            const schema = try j.field(try g.declaration(c), "schema");
            return .{
                .graph = g,
                .package = package,
                .c = c,
                .schema = schema,
                .request = request,
                .target_digest = g.modules.digest(try j.str(c, "plugin")) orelse return error.MissingPackage,
                .editing = editing,
            };
        }

        fn rows(self: *Edge) ?*const @import("../editing/row_index.zig").Directory {
            const snapshot = self.graph.pinned orelse return null;
            return snapshot.rowIndexById(self.id() catch return null);
        }

        fn context(self: *Edge) Bridge.Context {
            const g = self.graph;
            var call_scope = g.modules.callScope(self.package);
            call_scope.selected = self.selected;
            return .{
                .user = self,
                .rows = self.rows(),
                .read = read,
                .format = format,
                .catalog = catalog,
                .selectKeys = if (self.c != .null) selectKeys else null,
                .asset = asset,
                .asset_digest = assetDigest,
                .file_digest = fileDigest,
                .store = if (self.editing and self.chunk == null) store else null,
                .output = if (self.chunk != null) .{ .write = writeOutput, .reset = resetOutput } else null,
                .progress = if (g.scope != null and g.scope.?.progress != null) progress else null,
                .trace = if (self.c != .null and g.recorder() != null) observed else null,
                .scope = call_scope,
                .file = file,
                .message = g.detail,
                .state_key = self.state_key,
                .pool = &g.pool,
                .access = g.access,
                .available = @import("projection_cache.zig").available,
                .recover = recover,
                .stage_point = stagePoint,
                // For a shared computation the ticket consults all live
                // subscribers. Only the caller's own result uses g.cancel.
                .cancel = if (self.flight.cache != null) null else g.cancel,
                .waiting = waiting,
                .stopped = if (self.flight.cache != null or (g.scope != null and g.scope.?.stopped != null)) stopped else null,
            };
        }

        fn id(self: *Edge) !i64 {
            return j.id(try j.field(self.c, "id"));
        }
        const PointAccess = struct {
            cache: *Results.Cache,
            reads: *Reads.Reads,
            log: ?*@import("../playback/checkpoints.zig").Log,
        };
        fn pointAccess(e: *Edge, series: S, position: u64, bytes: ?usize) ?PointAccess {
            const g = e.graph;
            const reads = g.recorder();
            const log = if (g.trace) |t| &t.checkpoints else null;
            const blocked = g.historyBlocked();
            if (blocked == null and reads != null) return .{ .cache = g.modules.results.?, .reads = reads.?, .log = log };
            if (log) |l| l.add(e.id() catch return null, series, position, .{
                .op = if (bytes != null) .checkpoint else .restore,
                .position = if (bytes != null) position else null,
                .bytes = bytes orelse 0,
                .status = .skipped,
                .reason = blocked orelse .untracked,
            });
            return null;
        }
        fn recover(raw: *anyopaque, series: S, position: u64, found: *u64) anyerror!?V {
            const e: *Edge = @ptrCast(@alignCast(raw));
            const access = e.pointAccess(series, position, null) orelse return null;
            return access.cache.recoverPoint(series, position, found, access.reads, &e.graph.pool, access.log);
        }
        fn stagePoint(raw: *anyopaque, series: S, position: u64, bytes: S) bool {
            const e: *Edge = @ptrCast(@alignCast(raw));
            const g = e.graph;
            const access = e.pointAccess(series, position, bytes.len) orelse return false;
            g.checkpoints.stage(access.cache, series, position, bytes, access.reads, &g.pool) catch |err| {
                if (access.log) |log| log.add(access.reads.id, series, position, .{
                    .op = .checkpoint,
                    .position = position,
                    .bytes = bytes.len,
                    .status = .skipped,
                    .reason = switch (err) {
                        error.BatchFull => .batchFull,
                        error.Uncacheable, error.TooManyInputs => .tooManyInputs,
                        error.NoRoom, error.OutOfMemory => .memory,
                        else => .unavailable,
                    },
                });
                return false;
            };
            if (access.log) |log| log.add(access.reads.id, series, position, .{
                .op = .checkpoint,
                .position = position,
                .bytes = bytes.len,
                .status = .staged,
            });
            return true;
        }
        fn upstream(self: *Edge, n: i64) !V {
            const g = self.graph;
            const formats = found: {
                for (self.args_refs) |ref| if (n == ref.id) break :found ref.formats;
                const declared = try self.refs.get(g.a, g.pinned, self.c, self.schema, self.target_digest, n) orelse return error.UndeclaredReference;
                if (g.recorder()) |reads| try reads.connection(try self.id(), n, false);
                break :found declared.*;
            };
            const c = try j.comp(g.a, g.snapshot, n);
            if (!j.has(formats, try g.formatFor(c))) return error.ProjectionMismatch;
            return c;
        }
        fn read(raw: *anyopaque, n: i64, req: V) anyerror!V {
            const e: *Edge = @ptrCast(@alignCast(raw));
            const g = e.graph;
            const c = try e.upstream(n);
            return g.render(c, try g.sample(c, req, true), e.depth + 1);
        }
        fn preview(raw: *anyopaque) anyerror!V {
            const e: *Edge = @ptrCast(@alignCast(raw));
            return e.graph.render(e.c, e.request, 0);
        }
        fn format(raw: *anyopaque, n: i64) anyerror!S {
            const e: *Edge = @ptrCast(@alignCast(raw));
            const c = try e.upstream(n);
            // A composition cannot change its plugin or projection.
            try e.graph.recordOwner(n);
            return e.graph.formatFor(c);
        }
        fn catalog(raw: *anyopaque, n: i64, name: S, query: V) anyerror!V {
            const e: *Edge = @ptrCast(@alignCast(raw));
            const g = e.graph;
            _ = try e.upstream(n);
            const result = try Catalog.resolve(g.a, g.snapshot, g.modules, n, name);
            const items = try result.descriptors(g.a, query, g.pinned);
            if (g.recorder()) |reads| {
                try reads.resolvedOrigin(result);
                try reads.query(n, name, query, true);
            }
            return items;
        }
        fn selectKeys(raw: *anyopaque, path: S, query: V) anyerror!V {
            const e: *Edge = @ptrCast(@alignCast(raw));
            const g = e.graph;
            const values = try j.field(e.c, "values");
            const result = try Catalog.selectKeys(g.a, e.schema, values, path, query, e.rows());
            if (g.recorder()) |reads| try reads.query(try e.id(), path, query, false);
            return result;
        }
        fn trackAsset(e: *Edge, n: i64) !void {
            const g = e.graph;
            if (std.mem.findScalar(i64, e.args_assets, n) == null) {
                if (try e.assets.get(g.a, g.pinned, e.c, e.schema, e.target_digest, n) == null) return error.UndeclaredAsset;
                if (g.recorder()) |reads| try reads.connection(try e.id(), n, true);
            }
            if (j.get(try j.field(g.snapshot, "assets"), try j.key(g.a, n)) != null)
                if (g.recorder()) |reads| try reads.asset(n);
        }
        fn assetDigest(raw: *anyopaque, n: i64) anyerror!S {
            const e: *Edge = @ptrCast(@alignCast(raw));
            try e.trackAsset(n);
            return Assets.contentDigest(e.graph.a, e.graph.assetSnapshot(), n);
        }
        fn asset(raw: *anyopaque, n: i64) anyerror!S {
            const e: *Edge = @ptrCast(@alignCast(raw));
            const g = e.graph;
            try e.trackAsset(n);
            // Committed bytes belong to the snapshot. Cache only the slice
            // and any alignment fixup needed for a staged gesture.
            if (g.borrowed_assets.get(n)) |bytes| return bytes;
            const data = try Assets.read(g.a, g.assetSnapshot(), n);
            try g.borrowed_assets.put(g.a, n, data);
            return data;
        }
        fn store(raw: *anyopaque, title: S, bytes: S) anyerror!i64 {
            const e: *Edge = @ptrCast(@alignCast(raw));
            const g = e.graph;
            if (g.scope) |scope| {
                if (scope.store) |stage| return stage(scope.user, title, bytes);
            }
            return Assets.store(g.a, g.draft orelse return error.MissingAssetDraft, title, bytes);
        }
        fn writeOutput(raw: *anyopaque, name: S, offset: u64, bytes: S) anyerror!void {
            const e: *Edge = @ptrCast(@alignCast(raw));
            try e.graph.scope.?.output.?.write(name, offset, bytes);
        }

        // The frame and its CTMemory remain on the caller's stack. Release
        // the whole evaluation (including pending reads and device resources)
        // before recycling this chunk's nodes, evidence and memo tables.
        fn resetOutput(raw: *anyopaque) void {
            const e: *Edge = @ptrCast(@alignCast(raw));
            const g = e.graph;
            g.deinit();
            e.refs = .{};
            e.assets = .{};
            g.detail.* = null;
            _ = e.chunk.?.reset(.free_all);
            g.* = .{ .a = g.a, .modules = g.modules, .snapshot = g.snapshot, .pinned = g.pinned, .detail = g.detail, .scope = g.scope };
        }
        fn stopped(raw: *anyopaque) bool {
            const e: *Edge = @ptrCast(@alignCast(raw));
            if (e.flight.cache != null) return e.flight.cancelled();
            const scope = e.graph.scope.?;
            return scope.stopped.?(scope.user);
        }
        fn progress(raw: *anyopaque, fraction: f64, message: S) anyerror!bool {
            const e: *Edge = @ptrCast(@alignCast(raw));
            const scope = e.graph.scope.?;
            return scope.progress.?(scope.user, fraction, message);
        }
        /// Published resources can be opened only by the selection in the
        /// target logic or the normalized arguments of this particular action.
        fn openSelected(e: *Edge, name: S, key: S, path: S, entries: []const Schema.Resource) !?[:0]const u8 {
            for (entries) |r| {
                if (!j.eq(r.package, name) or !j.eq(r.key, key)) continue;
                const offer = try r.resolve(e.graph.modules);
                const base = try j.str(offer, "path");
                if (path.len != 0 and !@import("../repository/packages.zig").inside(path)) return error.InvalidPath;
                const target = if (path.len == 0) base else try e.graph.a.print("{s}/{s}", .{ base, path });
                try e.graph.modules.require(name);
                try e.graph.recordPackage(name);
                return e.graph.files.get(e.graph.a, e.graph.modules, name, target);
            }
            return error.UndeclaredResource;
        }

        fn fileDigest(raw: *anyopaque, caller: S, package: S, path: S) anyerror!?[:0]const u8 {
            // Resolve through the same selection, dependency trace and file
            // lease as a real file read. Never expose unrelated package IDs.
            _ = try file(raw, caller, package, path) orelse return null;
            const e: *Edge = @ptrCast(@alignCast(raw));
            const name = if (package.len == 0) caller else package[0 .. std.mem.findScalar(u8, package, '/') orelse package.len];
            const sha = e.graph.modules.digest(name) orelse return error.MissingPackage;
            return try e.graph.a.dupeSentinel(u8, sha, 0);
        }

        /// Own files, declared data packages or a selected resource.
        fn file(raw: *anyopaque, caller: S, package: S, path: S) anyerror!?[:0]const u8 {
            const e: *Edge = @ptrCast(@alignCast(raw));
            const modules = e.graph.modules;
            const name = if (package.len == 0) caller else package;
            if (std.mem.findScalar(u8, name, '/')) |i| {
                const prefix = name[0..i];
                const key = name[i + 1 ..];
                if (e.args_resources.len != 0) {
                    if (e.openSelected(prefix, key, path, e.args_resources)) |result| return result else |err| if (err != error.UndeclaredResource) return err;
                }
                if (e.c == .null) return error.UndeclaredResource;
                if (e.graph.recorder()) |reads| try reads.selection(try e.id(), name);
                const selected = try Schema.resources(e.graph.a, e.schema, try j.field(e.c, "values"));
                return e.openSelected(prefix, key, path, selected);
            }
            if (!modules.declaresFile(caller, name)) return error.UndeclaredDependency;
            try e.graph.recordPackage(name);
            return e.graph.files.get(e.graph.a, modules, name, path);
        }

        fn observed(raw: *anyopaque, path: S, kind: Bridge.Observation) anyerror!void {
            const e: *Edge = @ptrCast(@alignCast(raw));
            if (e.graph.recorder()) |reads| try reads.observe(try e.id(), path, kind);
        }
    };

    fn assetSnapshot(self: *Graph) V {
        return if (self.draft) |draft| draft.* else self.snapshot;
    }

    // A plugin can construct a request without passing through the transport.
    // Leave a level for the terminal response containing the request.
    fn requestDepth(v: V, remaining: usize) !void {
        const children = switch (v) {
            .object => v.object.values(),
            .array => v.array.items,
            else => return,
        };
        if (remaining == 0) return error.TooDeep;
        for (children) |child| try requestDepth(child, remaining - 1);
    }

    fn sample(self: *Graph, c: V, req: V, nested: bool) !V {
        errdefer {
            const id = j.get(c, "id") orelse V.null;
            if (id == .integer) self.detail.* = self.a.print("#{d} request {s}", .{ id.integer, self.detail.* orelse "/" }) catch self.detail.*;
        }
        if (req != .object) return error.ExpectedRequest;
        const fmt = self.modules.format(try self.formatFor(c)) orelse return error.MissingFormat;
        const schema = j.get(fmt, "request");
        const declared = if (schema) |s| try j.field(s, "fields") else j.empty;
        var local = j.empty;
        for (req.object.keys(), req.object.values()) |key, value| {
            if (declared.object.contains(key)) {
                try local.object.put(self.a, key, value);
            } else if (!nested and !format_rules.contains(&format_rules.layoutFields, key)) {
                self.detail.* = Schema.fieldPath(self.a, key);
                return error.UnknownRequestField;
            }
        }
        // Normalize once, before memoization, sharing, tracing or invoking code.
        // Layout needed only by a viewer must not split the underlying sample.
        const norm = try Schema.normalizeAt(self.a, schema orelse return j.empty, local, null, self.detail);
        try requestDepth(norm, 255);
        for (format_rules.layoutFields) |key| {
            if (j.get(norm, key)) |v| {
                errdefer self.detail.* = Schema.fieldPath(self.a, key);
                _ = try format_rules.requestSize(v);
            }
        }
        format_rules.checkArea(norm) catch |err| {
            self.detail.* = "/width × /height";
            return err;
        };
        _ = media.region(fmt, norm) catch |err| {
            self.detail.* = "/region";
            return err;
        };
        return norm;
    }

    fn render(self: *Graph, c: V, request: V, depth: usize) anyerror!V {
        if (self.cancel) |flag| if (flag.load(.acquire)) return error.Cancelled;
        if (depth > 256) return error.ReferenceDepth;
        const n = try j.id(try j.field(c, "id"));
        const bucket = Bucket{ .id = n, .parameters = parameterHash(request) };
        if (self.memo.get(bucket)) |entries| {
            for (entries.items) |item| if (merge.equal(item.request, request)) {
                if (self.recorder()) |parent| try parent.absorb(item.inputs);
                if (self.trace) |trace| try trace.record(self, n, depth, request, item.result, true);
                return item.result;
            };
        }
        // Capture the complete provenance for this exact request even if
        // another caller later reuses the result without executing the plugin.
        const parent = self.recorder();
        var local = Reads.Reads{ .a = self.a, .base = self.snapshot, .pinned = self.pinned, .id = n, .modules = self.modules, .caller = parent };
        const saved = self.scope;
        self.scope = saved orelse Scope.tracking(&local);
        self.scope.?.reads = &local;
        defer self.scope = saved;
        // Explicit measurement bypasses shared results. A video stream
        // caches its final pixels separately. The live audio path never waits.
        const shared = if (self.sharing != .off and (self.sharing == .all or depth > 0) and
            self.trace == null and self.draft == null and
            !(if (saved) |scope| scope.background else false)) self.modules.results else null;
        if (shared) |cache| {
            if (try cache.acquire(request, &local, &self.pool, self.cancel, self.stamp())) |cached| {
                if (parent) |reads| try reads.absorb(local.inputs);
                const slot = try self.memo.getOrPut(self.a, bucket);
                if (!slot.found_existing) slot.value_ptr.* = .empty;
                try slot.value_ptr.append(self.a, .{ .request = request, .result = cached, .inputs = local.inputs });
                return cached;
            }
        }
        try local.owner(n);
        const package = try j.str(c, "plugin");
        var edge = try Edge.forTarget(self, c, request, package, false);
        edge.depth = depth;
        edge.flight = .{ .cache = shared, .snapshot = self.snapshot, .id = n, .request = request, .first = .{ .cancel = self.cancel } };
        defer edge.flight.close();
        edge.state_key = try j.key(self.a, n);
        if (self.warm) |lane| {
            // The snapshot is settled by now, including any private preview.
            if (!lane.open) lane.begin(self.a, self.snapshot, self.modules, &self.pool);
            try lane.inherit(edge.state_key.?, &local);
        } else if (self.state_inputs.get(n)) |prior| try local.absorb(prior);
        const fnptr = try self.modules.symbol(package, "ct_render");
        const timer = @import("projection_cache.zig");
        const start = if (shared != null) timer.clock() else 0;
        errdefer self.diagnose(package, "ct_render");
        const result = try Bridge.invoke(self.a, edge.context(), fnptr, "ct_render", try j.field(c, "values"), request, null, j.empty);
        const fmt = self.modules.format(try self.formatFor(c)) orelse return error.MissingFormat;
        const image = try media.check(&self.pool, try self.transportFor(c), request, result, try media.region(fmt, request));
        if (self.trace) |trace| try trace.record(self, n, depth, request, result, false);
        if (self.warm) |lane| {
            try lane.remember(edge.state_key.?, &self.pool, &local);
        } else if (self.pool.states.contains(edge.state_key.?)) {
            try self.state_inputs.put(self.a, n, local.inputs);
        }
        if (edge.flight.cancelled()) return error.Cancelled;
        if (shared) |cache| {
            if (image) |leaf| try self.pool.promoteImage(self.a, leaf);
            cache.save(request, result, &self.pool, &local, timer.clock() -| start, &edge.flight);
        }
        // The shared upstream is now complete. Never continue the
        // cancelled caller's private downstream chain on its behalf.
        if (self.cancel) |flag| if (flag.load(.acquire)) return error.Cancelled;
        if (parent) |reads| try reads.absorb(local.inputs);
        // A nested render may have grown the hash map during the invocation.
        const slot = try self.memo.getOrPut(self.a, bucket);
        if (!slot.found_existing) slot.value_ptr.* = .empty;
        try slot.value_ptr.append(self.a, .{ .request = request, .result = result, .inputs = local.inputs });
        return result;
    }

    // Only terminal calls encode media. Reads and ct_draw.preview receive
    // original projection values, including private byte and resource leaves.
    fn present(self: *Graph, c: V, request: V, transport: S, result: V, kind: enum { projection, player, editor }) !V {
        const name = try self.formatFor(c);
        const fmt = self.modules.format(name) orelse return error.MissingFormat;
        const split = j.eq(transport, "av") and media.supportsSignal(fmt);
        const tile = if (kind == .projection) try media.region(fmt, request) else null;
        var out = try media.terminal(self.a, &self.pool, transport, request, result, self.raw, split, tile, kind == .player, .{ .modules = self.modules, .detail = self.detail });
        // The observer may outlive the graph, a cached block and even the
        // space. Detach at this one boundary, while the loans are still live.
        if (!self.borrow_raw) if (self.raw) |raw| try raw.detach(self.a, &self.pool);
        try out.object.put(self.a, "format", j.string(name));
        try out.object.put(self.a, "id", try j.field(c, "id"));
        try out.object.put(self.a, "revision", try j.field(self.snapshot, "revision"));
        if (self.trace) |trace| try out.object.put(self.a, "stats", try j.obj(self.a, .{
            .renders = j.int(trace.renders),
            .memoHits = j.int(trace.hits),
            .bytes = j.int(trace.bytes),
            .samples = V{ .array = trace.samples },
            .truncated = V{ .bool = trace.renders + trace.hits > trace.samples.items.len },
            .checkpoints = V{ .array = trace.checkpoints.events },
            .checkpointsTruncated = V{ .bool = trace.checkpoints.truncated },
        }));
        return out;
    }

    pub fn observation(self: *Graph, n: i64, request: V) !V {
        return self.observationWithDigest(n, request, null);
    }

    pub fn observationWithDigest(self: *Graph, n: i64, request: V, digest: ?*S) !V {
        errdefer self.checkpoints.finish(null);
        const c = try j.comp(self.a, self.snapshot, n);
        const req = try self.sample(c, request, false);
        const projection = try self.render(c, req, 0);
        if (digest) |out| out.* = try @import("projection_digest.zig").digest(self.a, &self.pool, projection);
        const result = try self.present(c, req, try self.transportFor(c), projection, .projection);
        self.publishHistory();
        return result;
    }

    fn playerSpec(self: *Graph, c: V, player: S) !V {
        try self.modules.authoring(player);
        const m = self.modules.manifest(player) orelse return error.MissingPackage;
        const spec = j.get(m, "player") orelse return error.MissingPlayer;
        if (!j.eq(try j.str(spec, "for"), try self.formatFor(c))) return error.PlayerFormatMismatch;
        return spec;
    }

    /// Resolve only the selected entry points. Referenced compositions and
    /// optional providers are discovered by the actual sample, if requested.
    pub fn prepareCode(self: *Graph, c: V, player: ?S) !void {
        if (player) |name| _ = try self.playerSpec(c, name);
        _ = try self.modules.symbol(try j.str(c, "plugin"), "ct_render");
        if (player) |name| {
            if (self.cancel) |flag| if (flag.load(.acquire)) return error.Cancelled;
            _ = try self.modules.symbol(name, "ct_play");
        }
    }

    pub fn play(self: *Graph, n: i64, request: V, player: S) !V {
        errdefer self.checkpoints.finish(null);
        const c = try j.comp(self.a, self.snapshot, n);
        const spec = try self.playerSpec(c, player);
        const base = try self.sample(c, request, false);
        const transport = try j.str(spec, "as");
        const req = try media.outputRequest(self.a, base, request, transport);
        const fnptr = try self.modules.symbol(player, "ct_play");
        const key = try self.a.print("{d}/{s}", .{ n, player });
        const parent = self.recorder();
        var local = Reads.Reads{ .a = self.a, .base = self.snapshot, .pinned = self.pinned, .id = n, .modules = self.modules, .caller = parent };
        const saved = self.scope;
        self.scope = saved orelse Scope.tracking(&local);
        self.scope.?.reads = &local;
        defer self.scope = saved;
        if (self.warm) |lane| {
            if (!lane.open) lane.begin(self.a, self.snapshot, self.modules, &self.pool);
            // A player's own state follows everything its projection read.
            try lane.inherit(key, &local);
        }
        const projection = try self.render(c, base, 0);
        // No logic, references or local selections are visible to a player.
        var edge = Edge{
            .graph = self,
            .package = player,
            .state_key = key,
        };
        errdefer self.diagnose(player, "ct_play");
        const result = try Bridge.invoke(self.a, edge.context(), fnptr, "ct_play", projection, req, null, j.empty);
        if (self.warm) |lane| try lane.remember(key, &self.pool, &local);
        if (parent) |reads| try reads.absorb(local.inputs);
        var out = try self.present(c, req, transport, result, .player);
        try out.object.put(self.a, "player", j.string(player));
        self.publishHistory();
        return out;
    }

    const Editor = struct { package: S, spec: V };

    fn resolveEditor(self: *Graph, c: V, full: S) !Editor {
        const split = std.mem.findScalar(u8, full, '/') orelse return error.InvalidEditor;
        const package = full[0..split];
        const local = full[split + 1 ..];
        if (package.len == 0 or local.len == 0 or std.mem.findScalar(u8, local, '/') != null) return error.InvalidEditor;
        const m = self.modules.manifest(package) orelse return error.MissingPackage;
        const spec = j.get(j.get(m, "editors") orelse .null, local) orelse return error.UnknownEditor;
        if (!j.eq(try j.str(spec, "target"), try j.str(c, "plugin"))) return error.EditorTargetMismatch;
        try self.modules.authoring(package);
        try self.modules.require(package);
        return .{ .package = package, .spec = spec };
    }

    pub fn editor(self: *Graph, n: i64, full: S) !V {
        return (try self.resolveEditor(try j.comp(self.a, self.snapshot, n), full)).spec;
    }

    pub fn canMonitor(spec: V) bool {
        const presentation = j.get(spec, "presentation") orelse return false;
        const flag = j.get(presentation, "monitor") orelse return false;
        return flag == .bool and flag.bool;
    }

    pub fn monitorAudio(spec: V, request: V) bool {
        return canMonitor(spec) and j.eq(j.str(request, "signal") catch "", "audio");
    }

    fn settings(self: *Graph, spec: V, view: V, logic: V) !V {
        const schema = try @import("../views/bindings.zig").expanded(self.a, self.modules, spec);
        const value = try Schema.normalizeAt(self.a, schema, view, logic, self.detail);
        try Schema.verifyLinksAt(self.a, schema, value, logic, self.snapshot, self.modules, self.detail);
        return value;
    }

    /// Pin the viewer's own layout and position for the gesture. A preview
    /// or an action of its target uses the projection request alone.
    fn lookedAt(self: *Graph, c: V, request: V, transport: S, monitor: bool) !struct { base: V, own: V } {
        const scale = j.get(request, "scale");
        if (scale) |v| {
            const n: f64 = switch (v) {
                .integer => |x| @floatFromInt(x),
                .float => |x| x,
                else => return error.InvalidScale,
            };
            if (!(n >= 0.5 and n <= 8)) return error.InvalidScale;
        }
        var plain = try j.copy(self.a, request);
        _ = plain.object.orderedRemove("scale");
        _ = plain.object.orderedRemove("position");
        // The editor can supply sound even for a data-only projection.
        // Only a native AV selector also applies to ct_draw.preview.
        if (monitor) {
            const format = self.modules.format(try self.formatFor(c)) orelse return error.MissingFormat;
            if (!media.supportsSignal(format)) _ = plain.object.orderedRemove("signal");
        }
        const base = try self.sample(c, plain, false);
        var own = try media.outputRequest(self.a, base, plain, transport);
        if (monitor) try own.object.put(self.a, "signal", j.string("audio"));
        if (scale) |v| try own.object.put(self.a, "scale", v);
        try own.object.put(self.a, "position", j.get(request, "position") orelse j.empty);
        return .{ .base = base, .own = own };
    }

    pub fn draw(self: *Graph, n: i64, request: V, full: S, view: V) !V {
        errdefer self.checkpoints.finish(null);
        const c = try j.comp(self.a, self.snapshot, n);
        const owner = try self.resolveEditor(c, full);
        const monitor = monitorAudio(owner.spec, request);
        const transport = if (monitor) "audio" else try j.str(owner.spec, "as");
        const looked = try self.lookedAt(c, request, transport, monitor);
        const req = looked.own;
        const logic = try j.field(c, "values");
        // An editor can construct resources before asking for its first
        // preview. Restore the lane while the shared pool is still empty.
        if (self.warm) |lane| if (!lane.open) lane.begin(self.a, self.snapshot, self.modules, &self.pool);
        var edge = try Edge.forTarget(self, c, looked.base, owner.package, false);
        try self.recordOwner(n);
        var ctx = edge.context();
        ctx.editor = full;
        ctx.appearance_name = self.appearance;
        ctx.preview = Edge.preview;
        ctx.view = try self.settings(owner.spec, view, logic);
        const fnptr = try self.modules.symbol(owner.package, "ct_draw");
        errdefer self.diagnose(full, "ct_draw");
        const result = try Bridge.invoke(self.a, ctx, fnptr, "ct_draw", logic, req, null, j.empty);
        const targets_api = @import("../editing/draw_targets.zig");
        const drawing = if (monitor)
            targets_api.Drawing{ .output = result }
        else
            try targets_api.unpack(self.a, result, req, transport, self.detail);
        var out = try self.present(c, req, transport, drawing.output, .editor);
        if (drawing.targets) |targets| try out.object.put(self.a, "targets", targets);
        if (drawing.plot) |plot| try out.object.put(self.a, "plot", plot);
        try out.object.put(self.a, "editor", j.string(full));
        try out.object.put(self.a, "view", ctx.view);
        self.publishHistory();
        return out;
    }

    pub fn interact(self: *Graph, n: i64, request: V, full: S, view: V, event: V, gesture: V) !V {
        const c = try j.comp(self.a, self.snapshot, n);
        const owner = try self.resolveEditor(c, full);
        const pointer = j.get(owner.spec, "pointer") orelse return error.ReadOnlyEditor;
        if (!pointer.bool) return error.ReadOnlyEditor;
        if (event != .object or gesture != .object) return error.InvalidGesture;
        const transport = try j.str(owner.spec, "as");
        const looked = try self.lookedAt(c, request, transport, false);
        const req = looked.own;
        const logic = try j.field(c, "values");
        var edge = try Edge.forTarget(self, c, looked.base, owner.package, true);
        try self.recordOwner(n);
        var ctx = edge.context();
        ctx.editor = full;
        ctx.view = try self.settings(owner.spec, view, logic);
        ctx.gesture = gesture;
        const fnptr = try self.modules.symbol(owner.package, "ct_interact");
        errdefer self.diagnose(full, "ct_interact");
        var reply = try Bridge.invoke(self.a, ctx, fnptr, "ct_interact", logic, req, null, event);
        if (reply != .object) return error.InvalidInteractionResult;
        for (reply.object.keys(), reply.object.values()) |name, value| {
            if (value != .object or (!j.eq(name, "gesture") and !j.eq(name, "view") and
                !j.eq(name, "action") and !j.eq(name, "position") and !j.eq(name, "values"))) return error.InvalidInteractionResult;
        }
        if (j.get(reply, "action")) |command| {
            if (j.get(reply, "values") != null) return error.InvalidInteractionResult;
            const name = try j.str(command, "name");
            if (command.object.count() != @as(usize, if (command.object.contains("args")) 2 else 1))
                return error.InvalidInteractionResult;
            const args = j.get(command, "args") orelse j.empty;
            if (args != .object) return error.InvalidInteractionResult;
            // A gesture can only issue a synchronous action of its target.
            const prepared = try self.prepareAction(c, name, args, looked.base, false);
            const values = try self.runAction(c, name, prepared);
            _ = reply.object.orderedRemove("action");
            try reply.object.put(self.a, "values", values);
        }
        return reply;
    }

    const Prepared = struct { schema: V, args: V, request: V, selected: ?Selection };
    fn prepareAction(self: *Graph, c: V, name: S, args: V, request: V, background: bool) !Prepared {
        const m = try self.declaration(c);
        const spec = j.get(j.get(m, "actions") orelse .null, name) orelse return error.UnknownAction;
        const bg = j.get(spec, "background") orelse V{ .bool = false };
        if (bg.bool and !background) return error.RequiresBackgroundJob;
        if (!bg.bool and background) return error.NotBackgroundAction;
        if (self.scope) |scope| if (scope.output != null and !(j.get(spec, "output") orelse V{ .bool = false }).bool)
            return error.OutputNotSupported;
        const selected = capabilities.select(self.modules, spec, args) catch |err| {
            self.detail.* = try self.a.print("{s} /provider ({s})", .{ name, j.str(args, "provider") catch "" });
            return err;
        };
        const schema = try capabilities.forCall(self.a, self.modules, spec, selected);
        const logic = try j.field(c, "values");
        const values = try Schema.normalizeAt(self.a, schema, args, logic, self.detail);
        try Schema.verifyLinksAt(self.a, schema, values, logic, self.assetSnapshot(), self.modules, self.detail);
        return .{ .schema = schema, .selected = selected, .args = values, .request = try self.sample(c, request, false) };
    }

    fn runAction(self: *Graph, c: V, name: S, prepared: Prepared) !V {
        const package = try j.str(c, "plugin");
        var edge = try Edge.forTarget(self, c, prepared.request, package, true);
        edge.state_key = try j.key(self.a, try edge.id());
        const schema = prepared.schema;
        edge.selected = prepared.selected;
        if (prepared.selected) |choice| {
            try self.modules.require(choice.package);
            try self.recordPackage(choice.package);
        }
        edge.args_refs = try Schema.references(self.a, schema, prepared.args);
        edge.args_assets = try Assets.references(self.a, schema, prepared.args);
        edge.args_resources = try Schema.resources(self.a, schema, prepared.args);
        try self.recordOwner(try edge.id());
        const fnptr = try self.modules.symbol(package, "ct_action");
        errdefer self.diagnose(package, "ct_action");
        const values = try j.field(c, "values");
        if (self.scope) |scope| if (scope.output != null) {
            var arena = std.heap.ArenaAllocator.init(std.heap.c_allocator);
            defer arena.deinit();
            var block = Graph{ .a = arena.allocator(), .modules = self.modules, .snapshot = self.snapshot, .pinned = self.pinned, .detail = self.detail, .scope = scope };
            defer block.deinit();
            errdefer if (self.detail.*) |msg| {
                self.detail.* = self.a.dupe(u8, msg) catch null;
            };
            edge.graph = &block;
            edge.chunk = &arena;
            try Bridge.invokeOutput(self.a, block.a, edge.context(), fnptr, values, prepared.request, name, prepared.args);
            return values;
        };
        return Bridge.invoke(self.a, edge.context(), fnptr, "ct_action", values, prepared.request, name, prepared.args);
    }

    pub fn checkAction(self: *Graph, c: V, name: S, args: V, request: V) !V {
        const prepared = try self.prepareAction(c, name, args, request, self.scope != null and self.scope.?.background);
        var pins = try j.copy(self.a, try j.field(self.snapshot, "packages"));
        if (prepared.selected) |choice| try self.modules.include(self.a, &pins, choice.package, 0);
        try self.includeResources(&pins, prepared.schema, prepared.args);
        return pins;
    }

    pub fn action(self: *Graph, c: V, name: S, args: V, request: V) !V {
        const prepared = try self.prepareAction(c, name, args, request, self.scope != null and self.scope.?.background);
        return self.runAction(c, name, prepared);
    }
};

test {
    _ = @import("evaluate_test.zig");
    _ = @import("projection_digest.zig");
}

test "cancel, draft and non-recurring results discard already staged history" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = (try Results.Cache.create()) orelse return error.SkipZigTest;
    defer cache.release();
    var modules = Modules{ .a = a, .runtime = undefined, .cache_dir = "", .results = cache };
    var detail: ?S = null;
    var cancelled = std.atomic.Value(bool).init(false);
    var draft = j.empty;
    var graph = Graph{ .a = a, .modules = &modules, .snapshot = j.empty, .detail = &detail, .cancel = &cancelled };
    defer graph.deinit();
    var inputs = Reads.Reads{ .a = a, .base = j.empty, .modules = &modules, .id = 1 };
    const before = Results.available();
    for (0..4) |i| {
        try t.expect(graph.checkpoints.offer(graph.history().?, "render", 0, "state", &inputs, &graph.pool));
        switch (i) {
            0 => cancelled.store(true, .release),
            1 => graph.draft = &draft,
            2 => graph.pool.ephemeral = true,
            else => graph.checkpoints_disabled = true,
        }
        graph.publishHistory();
        try t.expectEqual(before, Results.available());
        cancelled.store(false, .release);
        graph.draft = null;
        graph.pool.ephemeral = false;
    }
}
