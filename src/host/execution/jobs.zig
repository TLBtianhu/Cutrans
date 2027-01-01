//! Per-space background actions. Ready results outlive their queue when
//! someone is evaluating a preview. Only the owner publishes an adoption.
const std = @import("std");
const j = @import("../values.zig");
const Modules = @import("../registry/modules.zig").Modules;
const schema = @import("../editing/schema.zig");
const Graph = @import("../evaluation/evaluate.zig").Graph;
const Snapshot = @import("../environment/store.zig").Snapshot;
const Assets = @import("../environment/assets.zig");
const A = j.A;
const V = j.V;
const S = j.S;
const eq = j.eq;
const heap = std.heap.c_allocator;
pub const Reads = @import("../editing/reads.zig").Reads;
pub const Output = struct { id: i64, title: S, bytes: S, sha: ?[64]u8 = null };

const Status = enum { queued, running, ready, failed, cancelled, committed, discarded };

// Only the worker touches Work until it publishes ready under the queue lock.
// Its pinned snapshot can outlive history eviction and even space closure.
const Work = struct {
    refs: std.atomic.Value(usize) = .init(1),
    arena: std.heap.ArenaAllocator = .init(heap),
    modules: Modules,
    owner: S,
    reads: Reads,
    pinned: *Snapshot,
    // Only used to report progress while running. Drop this back pointer
    // before publishing, so a preview can outlive both the job and its queue.
    job: ?*Job,
    args: V,
    request: V,
    values: V = .null,
    outputs: std.ArrayList(Output) = .empty,
    detail: ?S = null,

    fn create(job: *Job, modules: *Modules, pinned: *Snapshot, args: V, request: V, packages: V) !*Work {
        const w = try heap.create(Work);
        errdefer heap.destroy(w);
        w.* = .{ .pinned = pinned.retain(), .job = job, .modules = undefined, .reads = undefined, .args = undefined, .request = undefined, .owner = undefined };
        errdefer w.pinned.release();
        errdefer w.arena.deinit();
        const a = w.arena.allocator();
        w.owner = try j.str(try j.comp(a, pinned.value, job.id), "plugin");
        w.args = try j.clone(a, args);
        w.request = try j.clone(a, request);
        w.reads = .{ .a = a, .id = job.id, .base = pinned.value, .pinned = pinned, .modules = &w.modules };
        w.modules = try modules.snapshot(a, packages);
        return w;
    }
    fn runs(w: *const Work, name: S, digest: S) bool {
        // Keep the action provider. Its snapshot also contains every other
        // composition and optional data package, including those never read.
        // Other code is retained in memory. OpenFiles protects actual paths.
        return eq(w.owner, name) and eq(w.modules.digest(name) orelse return false, digest);
    }
    fn retain(w: *Work) *Work {
        _ = w.refs.fetchAdd(1, .monotonic);
        return w;
    }
    fn release(w: *Work) void {
        if (w.refs.fetchSub(1, .acq_rel) != 1) return;
        w.modules.deinit();
        w.pinned.release();
        w.arena.deinit();
        heap.destroy(w);
    }
    fn stopped(raw: *anyopaque) bool {
        const w: *Work = @ptrCast(@alignCast(raw));
        const job = w.job.?;
        job.queue.lock();
        defer job.queue.unlock();
        return job.status != .running;
    }
    fn progress(raw: *anyopaque, fraction: f64, message: S) anyerror!bool {
        const w: *Work = @ptrCast(@alignCast(raw));
        const job = w.job.?;
        job.queue.lock();
        defer job.queue.unlock();
        if (job.status != .running) return false;
        if (!eq(job.message, message)) {
            const copy = try heap.dupe(u8, message);
            heap.free(job.message);
            job.message = copy;
        }
        if (std.math.isFinite(fraction)) job.fraction = std.math.clamp(fraction, 0, 1);
        return true;
    }
    fn store(raw: *anyopaque, title: S, bytes: S) anyerror!i64 {
        const w: *Work = @ptrCast(@alignCast(raw));
        const n = try j.id(try j.field(w.reads.base, "next")) + @as(i64, @intCast(w.outputs.items.len));
        if (n >= 9007199254740991) return error.OutOfIds;
        const a = w.arena.allocator();
        const data = try Assets.copyAligned(a, bytes);
        try w.outputs.append(a, .{ .id = n, .title = try a.dupe(u8, title), .bytes = data, .sha = Assets.digest(data) });
        return n;
    }
    fn run(w: *Work) !void {
        var scratch = std.heap.ArenaAllocator.init(heap);
        defer scratch.deinit();
        const a = scratch.allocator();
        var diagnostic: ?S = null;
        errdefer {
            const msg = diagnostic orelse w.modules.diagnostic;
            if (msg.len != 0) w.detail = w.arena.allocator().dupe(u8, msg) catch null;
        }
        var graph = Graph{
            .a = a,
            .modules = &w.modules,
            .snapshot = w.reads.base,
            .pinned = w.pinned,
            .detail = &diagnostic,
            .scope = .{ .user = w, .background = true, .store = store, .progress = progress, .stopped = stopped, .reads = &w.reads },
        };
        defer graph.deinit();
        const comp = try j.comp(a, w.reads.base, w.reads.id);
        const proposed = try graph.action(comp, w.job.?.name, w.args, w.request);
        // Generate identity keys once. Every subsequent preview and adoption
        // must refer to exactly the same objects created by this action.
        const manifest = w.modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
        const spec = try j.field(manifest, "schema");
        w.values = try schema.normalize(w.arena.allocator(), spec, proposed);
        var snapshot = w.reads.base;
        if (w.outputs.items.len > 0) {
            // Link validation needs only the existence of staged ids. Bytes
            // stay private until the session materializes the proposed graph.
            snapshot = try j.copy(a, snapshot);
            var assets = try j.copy(a, try j.field(snapshot, "assets"));
            for (w.outputs.items) |output| try assets.object.put(a, try j.key(a, output.id), j.int(output.id));
            try snapshot.object.put(a, "assets", assets);
        }
        try schema.verifyLinks(a, spec, w.values, w.values, snapshot, &w.modules);
    }
    fn apply(w: *const Work, session: anytype, space: S, a: A, snap: V, op: S, args: V, detail: *?S) !V {
        // Compare package evidence to the consumer's current versions, not
        // the manifest snapshot captured when the job was queued.
        var reads = w.reads;
        reads.modules = session.modulesOf(space);
        try reads.verify(a, snap, detail);
        return session.jobResult(a, space, w.pinned, w.reads.id, w.values, w.outputs.items, op, args, detail);
    }
};

const Job = struct {
    queue: *Queue,
    key: S,
    id: i64,
    name: S,
    base_revision: i64,
    status: Status = .queued,
    fraction: f64 = 0,
    message: S = "",
    failure: S = "",
    work: ?*Work = null,
    checked: ?i64 = null,
    checked_library: u64 = 0,
    conflict: S = "",

    fn clear(job: *Job) void {
        if (job.work) |w| w.release();
        job.work = null;
        job.checked = null;
        heap.free(job.conflict);
        job.conflict = "";
    }
    fn destroy(job: *Job) void {
        job.clear();
        heap.free(job.name);
        heap.free(job.key);
        heap.free(job.message);
        heap.free(job.failure);
        heap.destroy(job);
    }

    // Session thread only, after the worker has yielded ownership. Cache just
    // the verdict for a revision, never tentative IDs or the merged values.
    fn check(job: *Job, session: anytype, snap: V) !void {
        const revision = try j.number(try j.field(snap, "revision"));
        if (job.checked == revision and job.checked_library == session.library.changes) return;
        var verification = std.heap.ArenaAllocator.init(heap);
        defer verification.deinit();
        var why: ?S = null;
        var reason: S = "";
        _ = job.work.?.apply(session, job.queue.space, verification.allocator(), snap, "job.check", j.empty, &why) catch |err| blk: {
            if (err == error.OutOfMemory) return err;
            reason = try heap.print("{s} {s}", .{ @errorName(err), why orelse "" });
            break :blk j.empty;
        };
        heap.free(job.conflict);
        job.conflict = reason;
        job.checked = revision;
        job.checked_library = session.library.changes;
    }

    fn report(job: *Job, session: anytype, a: A, snap: V, final: ?Status) !V {
        job.queue.lock();
        const status = final orelse job.status;
        const fraction = job.fraction;
        const msg = a.dupe(u8, job.message);
        job.queue.unlock();
        // job.check only tests inputs and the host's merge preconditions.
        // Plugin validation belongs to preview and adoption, never polling.
        if (status == .ready) try job.check(session, snap);
        return job.describe(a, try j.field(snap, "revision"), status, fraction, try msg);
    }

    fn describe(job: *const Job, a: A, revision: V, status: Status, fraction: f64, msg: S) !V {
        const staged = if (status == .ready) job.work.?.outputs.items.len else 0;
        const stale = status == .ready and job.conflict.len != 0;
        var out = try j.obj(a, .{
            .job = j.string(try a.dupe(u8, job.key)),
            .id = j.int(job.id),
            .name = j.string(try a.dupe(u8, job.name)),
            .status = j.string(@tagName(status)),
            .baseRevision = j.int(job.base_revision),
            .revision = revision,
            .progress = V{ .float = fraction },
            .message = j.string(msg),
            .stagedCount = j.int(@intCast(staged)),
            .stale = V{ .bool = stale },
        });
        if (stale) try out.object.put(a, "staleReason", j.string(try a.dupe(u8, job.conflict)));
        if (status == .failed) try out.object.put(a, "error", j.string(try a.dupe(u8, job.failure)));
        return out;
    }
};

// A queue may run different targets in parallel. Preserve per-target order
// even while a cancelled action is unwinding. Jobs stage private assets;
// only the one session writer assigns their published IDs during adoption.
const Queue = struct {
    const width = 2;
    io: std.Io,
    space: S,
    mutex: std.Io.Mutex = .init,
    condition: std.Io.Condition = .init,
    threads: [width]std.Thread = undefined,
    jobs: std.StringArrayHashMapUnmanaged(*Job) = .empty,
    active: [width]?*Job = @splat(null),
    closed: bool = false,
    exited: std.atomic.Value(usize) = .init(0),

    fn lock(q: *Queue) void {
        q.mutex.lockUncancelable(q.io);
    }
    fn unlock(q: *Queue) void {
        q.mutex.unlock(q.io);
    }

    fn running(q: *Queue, job: *Job) bool {
        return std.mem.findScalar(?*Job, &q.active, job) != null;
    }

    fn busy(q: *Queue, target: i64) bool {
        for (q.active) |slot| if (slot) |job| {
            if (job.id == target) return true;
        };
        return false;
    }

    fn worker(q: *Queue, index: usize) void {
        defer _ = q.exited.fetchAdd(1, .release);
        q.lock();
        defer q.unlock();
        while (!q.closed) {
            const job = for (q.jobs.values()) |item| {
                if (item.status == .queued and !q.busy(item.id)) break item;
            } else {
                q.condition.waitUncancelable(q.io, &q.mutex);
                continue;
            };
            q.active[index] = job;
            job.status = .running;
            const work = job.work.?;
            q.unlock();
            const outcome = work.run();
            q.lock();
            work.job = null;
            q.active[index] = null;
            // A plugin can ignore progress returning zero. Cancellation is
            // final even when the invocation later returns a valid proposal.
            if (job.status == .discarded) {
                job.destroy();
            } else if (job.status == .cancelled) {
                job.clear();
            } else if (outcome) |_| {
                job.fraction = 1;
                job.status = .ready;
            } else |err| {
                job.failure = heap.print("{s} {s}", .{ @errorName(err), work.detail orelse "" }) catch "";
                job.status = .failed;
                job.clear();
            }
        }
    }

    fn stop(q: *Queue) void {
        q.lock();
        defer q.unlock();
        q.closed = true;
        for (q.jobs.values()) |job| {
            if (q.running(job)) job.status = .discarded else job.destroy();
        }
        q.jobs.deinit(heap);
        q.condition.broadcast(q.io);
    }
    fn join(q: *Queue) void {
        for (q.threads) |thread| thread.join();
        heap.free(q.space);
        heap.destroy(q);
    }
};

// The request owns its key and reply. It pins only the immutable proposal,
// never a Job, a queue mutex, or the session that started the worker.
const Result = struct {
    key: S,
    space: S,
    work: *Work,
    receipt: V,
    committed: bool = false,

    fn apply(r: *Result, session: anytype, a: A, op: S, args: V, detail: *?S) !V {
        const snap = (session.spaces.get(r.space) orelse return error.MissingSpace).store.current();
        var check = std.heap.ArenaAllocator.init(heap);
        defer check.deinit();
        var why: ?S = null;
        _ = r.work.apply(session, r.space, check.allocator(), snap, "job.check", j.empty, &why) catch |err| {
            if (err == error.OutOfMemory) return err;
            detail.* = try a.print("任务结果已过期。{s} {s}", .{ @errorName(err), why orelse "" });
            return error.StaleJob;
        };
        const w = r.work;
        var out = try session.jobResult(a, r.space, w.pinned, w.reads.id, w.values, w.outputs.items, op, args, detail);
        if (eq(op, "job.commit")) {
            r.committed = true;
            r.receipt.object.getPtr("revision").?.* = out.object.get("revision").?;
            r.receipt.object.getPtr("createdAssets").?.* = out.object.get("createdAssets").?;
            return r.receipt;
        }
        if (eq(op, "job.observe")) {
            try out.object.put(a, "preview", .{ .bool = true });
            try out.object.put(a, "job", j.string(r.key));
        }
        return out;
    }
};

pub const Jobs = struct {
    queues: std.ArrayList(*Queue) = .empty,
    result: ?Result = null,

    pub fn deinit(self: *Jobs) void {
        if (self.result) |r| r.work.release();
        for (self.queues.items) |q| if (!q.closed) q.stop();
        for (self.queues.items) |q| q.join();
        self.queues.deinit(heap);
        self.* = .{};
    }

    /// Capture under the session lock; running jobs cannot be previewed.
    pub fn fork(self: *Jobs, a: A, args: V) !Jobs {
        const space = try j.str(args, "space");
        const key = try j.str(args, "job");
        const q = self.queue(space) orelse return error.MissingJob;
        const job = q.jobs.get(key) orelse return error.MissingJob;
        q.lock();
        const ready = job.status == .ready;
        q.unlock();
        if (!ready) return error.JobNotReady;
        // The queue worker never touches a ready job again. The session
        // owner can cancel it as soon as this function returns.
        var receipt = try job.describe(a, j.int(0), .committed, job.fraction, try a.dupe(u8, job.message));
        try receipt.object.put(a, "createdAssets", .null);
        const captured_space = try a.dupe(u8, space);
        const captured_key = try j.str(receipt, "job");
        return .{ .result = .{
            .key = captured_key,
            .space = captured_space,
            .receipt = receipt,
            .work = job.work.?.retain(),
        } };
    }

    /// The lock must stay held from here to mergeResult. A cancelled,
    /// discarded or already committed result may never be published again.
    pub fn checkResult(self: *Jobs, local: *const Jobs, a: A, snap: V, detail: *?S) !void {
        const r = local.result orelse return;
        const q = self.queue(r.space) orelse return error.MissingJob;
        const job = q.jobs.get(r.key) orelse return error.MissingJob;
        q.lock();
        const current = job.status == .ready and job.work == r.work;
        q.unlock();
        if (!current) return error.JobNotReady;
        r.work.reads.verify(a, snap, detail) catch |err| {
            if (err == error.OutOfMemory) return err;
            return error.StaleJob;
        };
    }

    /// Only after successfully publishing the corresponding Store revision.
    pub fn mergeResult(self: *Jobs, local: *const Jobs) void {
        const r = local.result orelse return;
        if (!r.committed) return;
        const q = self.queue(r.space).?;
        const job = q.jobs.get(r.key).?;
        q.lock();
        defer q.unlock();
        std.debug.assert(job.status == .ready and job.work == r.work);
        job.status = .committed;
        job.clear();
    }

    // A plugin may still be returning after cancel, discard or space closure.
    // The immutable package map is available until that invocation unwinds.
    pub fn uses(self: *Jobs, name: S, digest: S) bool {
        for (self.queues.items) |q| {
            q.lock();
            defer q.unlock();
            for (q.active) |slot| if (slot) |job| if (job.work.?.runs(name, digest)) return true;
            if (q.closed) continue;
            for (q.jobs.values()) |job| {
                if (job.work) |work| if (work.runs(name, digest)) return true;
            }
        }
        return false;
    }

    pub fn close(self: *Jobs, space: S) void {
        if (self.queue(space)) |q| q.stop();
    }

    fn queue(self: *Jobs, space: S) ?*Queue {
        var i: usize = 0;
        while (i < self.queues.items.len) {
            const q = self.queues.items[i];
            if (!q.closed and eq(q.space, space)) return q;
            if (q.exited.load(.acquire) == Queue.width) {
                self.queues.swapRemove(i).join();
            } else i += 1;
        }
        return null;
    }

    fn ensure(self: *Jobs, io: std.Io, space: S) !*Queue {
        if (self.queue(space)) |q| return q;
        try self.queues.ensureUnusedCapacity(heap, 1);
        const q = try heap.create(Queue);
        errdefer heap.destroy(q);
        q.* = .{ .io = io, .space = try heap.dupe(u8, space) };
        errdefer heap.free(q.space);
        for (&q.threads, 0..) |*thread, i| {
            thread.* = std.Thread.spawn(.{ .stack_size = 8 * 1024 * 1024 }, Queue.worker, .{ q, i }) catch |err| {
                q.stop();
                for (q.threads[0..i]) |previous| previous.join();
                return err;
            };
        }
        self.queues.appendAssumeCapacity(q);
        return q;
    }

    fn start(self: *Jobs, session: anytype, a: A, space: S, pinned: *Snapshot, snap: V, args: V, detail: *?S) !V {
        const base = pinned.value;
        const id = try j.id(try j.field(args, "id"));
        const name = try j.str(args, "name");
        const params = try j.field(args, "args");
        if (params != .object) return error.ExpectedActionArguments;
        const request = j.get(args, "request") orelse j.empty;
        const comp = try j.comp(a, base, id);
        if (j.get(args, "plugin")) |plugin| {
            if (!eq(try j.str(comp, "plugin"), try j.text(plugin))) return error.TargetMismatch;
        }
        var graph = Graph{ .a = a, .modules = session.modulesOf(space), .snapshot = base, .pinned = pinned, .detail = detail, .scope = .{ .user = self, .background = true } };
        defer graph.deinit();
        const packages = try graph.checkAction(comp, name, params, request);

        const q = try self.ensure(session.io, space);
        var token: [16]u8 = undefined;
        session.io.random(&token);
        const job = try heap.create(Job);
        job.* = .{ .queue = q, .id = id, .key = "", .name = "", .base_revision = try j.number(try j.field(base, "revision")) };
        errdefer job.destroy();
        job.key = try heap.print("j{x}", .{token});
        job.name = try heap.dupe(u8, name);
        job.work = try Work.create(job, session.modulesOf(space), pinned, params, request, packages);
        const out = try job.report(session, a, snap, null);
        q.lock();
        defer q.unlock();
        if (q.jobs.contains(job.key)) return error.DuplicateJob;
        try q.jobs.put(heap, job.key, job);
        q.condition.signal(q.io);
        return out;
    }

    /// Internal draft for playback. Its data must be captured in a Snapshot
    /// before releasing the result or returning control to another writer.
    pub fn preview(self: *Jobs, session: anytype, a: A, space: S, key: S, detail: *?S) !V {
        if (self.result) |*r| return r.apply(session, a, "job.snapshot", j.empty, detail);
        var local = try self.fork(a, try j.obj(a, .{ .space = j.string(space), .job = j.string(key) }));
        defer local.deinit();
        return local.result.?.apply(session, a, "job.snapshot", j.empty, detail);
    }

    pub fn call(self: *Jobs, session: anytype, a: A, op: S, args: V, detail: *?S) !V {
        const space = try j.str(args, "space");
        const store = &(session.spaces.get(space) orelse return error.MissingSpace).store;
        const snap = store.current();
        if (eq(op, "job.observe") or eq(op, "job.commit")) {
            if (self.result) |*r| return r.apply(session, a, op, args, detail);
            // Isolated callers already own the session throughout the call.
            var local = try self.fork(a, args);
            defer local.deinit();
            const answer = try local.result.?.apply(session, a, op, args, detail);
            self.mergeResult(&local);
            return answer;
        }
        if (eq(op, "job.start")) {
            const rev = try j.number(j.get(args, "revision") orelse try j.field(snap, "revision"));
            return self.start(session, a, space, try store.snapshotAt(rev), snap, args, detail);
        }
        const q = self.queue(space);
        if (eq(op, "job.list")) {
            var records = std.json.Array.init(a);
            if (q) |queue_ptr| {
                for (queue_ptr.jobs.values()) |job| try records.append(try job.report(session, a, snap, null));
            }
            return j.obj(a, .{ .jobs = V{ .array = records } });
        }
        const key = try j.str(args, "job");
        const owner = q orelse return error.MissingJob;
        const job = owner.jobs.get(key) orelse return error.MissingJob;
        if (eq(op, "job.status")) return job.report(session, a, snap, null);
        if (eq(op, "job.discard")) {
            const reply = try job.report(session, a, snap, .discarded);
            owner.lock();
            defer owner.unlock();
            _ = owner.jobs.orderedRemove(key);
            if (owner.running(job)) job.status = .discarded else job.destroy();
            return reply;
        }
        if (eq(op, "job.cancel")) {
            owner.lock();
            if (job.status == .queued or job.status == .running or job.status == .ready) {
                job.status = .cancelled;
                if (!owner.running(job)) job.clear();
            }
            owner.unlock();
            return job.report(session, a, snap, null);
        }
        return error.UnknownOperation;
    }
};
