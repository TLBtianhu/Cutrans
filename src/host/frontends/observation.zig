//! Bounded queue and stack lifetimes shared by windowed and headless owners.
//! A request owns its input and result. Disconnecting a subscriber can end
//! its wait without taking any storage away from an executing plugin.
const std = @import("std");
const transport = @import("transport.zig");
const heap = std.heap.c_allocator;

/// Test clients can supply an instrumented session with the same operations.
pub fn Scheduler(comptime host: type) type {
    return struct {
        const j = host.j;
        const Stream = if (@hasDecl(host, "frame_stream")) host.frame_stream.Stream else void;

        /// The queue holds at most one task per mounted lane. Cancelling a queued
        /// item unlinks it at once, so scrolling cannot leave abandoned work behind.
        const Queue = struct {
            first: ?*Request = null,
            last: ?*Request = null,
            len: usize = 0,

            fn append(self: *Queue, task: *Request) void {
                if (self.last) |tail| tail.next = task else self.first = task;
                self.last = task;
                self.len += 1;
            }

            fn take(self: *Queue) ?*Request {
                const task = self.first orelse return null;
                self.first = task.next;
                if (self.first == null) self.last = null;
                task.next = null;
                self.len -= 1;
                return task;
            }

            fn remove(self: *Queue, target: *Request) bool {
                var link = &self.first;
                var previous: ?*Request = null;
                while (link.*) |task| {
                    if (target == task) {
                        link.* = task.next;
                        if (self.last == task) self.last = previous;
                        task.next = null;
                        self.len -= 1;
                        return true;
                    }
                    link = &task.next;
                    previous = task;
                }
                return false;
            }
        };

        pub const Pool = struct {
            const Slot = struct {
                stack: host.suspension.Stack = .{},
                task: ?*Request = null,
                started: std.Io.Timestamp = undefined,
            };
            const capacity = 4;
            const limit = 512;
            // A command worker, one fairness reserve, four general workers and
            // one worker reserved for changing views. No worker per observer.
            const changing = 6;
            const worker_count = changing + 1;
            const read_limit = limit + capacity * worker_count;
            io: std.Io,
            workers: [worker_count]std.Thread = undefined,
            count: usize = 0,
            active: [worker_count]?*Request = @splat(null),
            // Only the owning thread looks at a stack. Slot.task includes parked
            // work and is read or assigned only while the mutex is held.
            slots: [worker_count][capacity]Slot = @splat(@splat(.{})),
            // Cost observations influence queue order only, never result identity.
            slow: [64]?u64 = @splat(null),
            mutex: std.Io.Mutex = .init,
            wake: std.Io.Condition = .init,
            reads: Queue = .{},
            commands: Queue = .{},
            quitting: bool = false,

            pub fn start(self: *Pool, io: std.Io) !void {
                self.* = .{ .io = io };
                errdefer self.stop();
                self.mutex.lockUncancelable(io);
                defer self.mutex.unlock(io);
                try self.ensureWorkers();
            }

            /// The desktop prewarms this pool. A headless runtime that only
            /// edits or requests exact frames never starts these threads.
            /// Under the queue lock, resume after a partial spawn failure.
            fn ensureWorkers(self: *Pool) !void {
                if (self.quitting) return error.Cancelled;
                // Reservations must cover both admission and execution. A queue
                // slot alone cannot get past a synchronous plugin on every thread.
                while (self.count < self.workers.len) : (self.count += 1)
                    self.workers[self.count] = try std.Thread.spawn(.{ .stack_size = 16 * 1024 * 1024 }, run, .{ self, self.count });
            }

            /// Only called on application shutdown, outside the session gate.
            pub fn stop(self: *Pool) void {
                self.mutex.lockUncancelable(self.io);
                self.quitting = true;
                for (&self.slots) |*row| for (row) |*slot| {
                    if (slot.task) |task| if (self.queue(task) == &self.reads) {
                        task.cancelled.store(true, .release);
                    };
                };
                var next = self.reads.first;
                while (next) |task| : (next = task.next) {
                    task.cancelled.store(true, .release);
                }
                self.wake.broadcast(self.io);
                self.mutex.unlock(self.io);
                for (self.workers[0..self.count]) |t| t.join();
                for (&self.slots) |*row| for (row) |*slot| {
                    slot.stack.deinit();
                };
            }

            fn queue(self: *Pool, task: *Request) *Queue {
                return if (task.retired != null or j.eq(task.op, "observe") or j.eq(task.op, "preview") or
                    (j.eq(task.op, "transaction") and j.get(task.args, "target") != null) or
                    j.eq(task.op, "job.observe") or j.eq(task.op, "job.snapshot") or
                    j.eq(task.op, "env.list") or j.eq(task.op, "organize.source") or j.eq(task.op, "graph.references")) &self.reads else &self.commands;
            }

            /// Only pure, versioned projections may share work. An editor's
            /// observation ID, gesture and settings belong to a particular view.
            fn join(self: *Pool, task: *Request) ?*Request {
                if (task.identity == null) return null;
                for (&self.slots) |*row| for (row) |*slot| {
                    if (slot.task) |other| if (other.matches(task)) return other;
                };
                var node = self.reads.first;
                while (node) |other| : (node = other.next) {
                    if (!other.matches(task)) continue;
                    // Promote an identical queued sample when a live view joins.
                    // Never mutate the channel of work already being executed.
                    if (other.channel == 0) other.channel = task.channel;
                    return other;
                }
                return null;
            }

            pub fn submit(self: *Pool, task: *Request) !*Request {
                self.mutex.lockUncancelable(self.io);
                defer self.mutex.unlock(self.io);
                if (self.join(task)) |other| {
                    other.subscribers += 1;
                    _ = other.refs.fetchAdd(1, .monotonic);
                    if (task.channel != 0) self.wake.broadcast(self.io);
                    return other;
                }
                const pending = self.queue(task);
                // Stream retirement owns an existing resource and must drain.
                const bound: usize = if (task.channel == 0) limit else read_limit;
                if (task.retired == null and pending.len >= bound) return error.ObservationQueueFull;
                pending.append(task);
                self.wake.broadcast(self.io);
                return task;
            }

            /// All concurrent endpoints enter here before starting a background read.
            pub fn dispatch(self: *Pool, session: *host.Session, a: j.A, op: j.S, args: j.V, detail: *?j.S, peer: ?transport.Connection) !j.V {
                if (j.eq(op, "observe")) {
                    const wanted = try host.demand.Request.parse(args);
                    if (wanted.mode == .latest) return self.waitLatest(session, a, wanted, detail, peer);
                }
                return session.background(a, op, args, detail, null, null);
            }

            /// Attached observers use the same bounded stacks as windows. The
            /// client waits on its subscription, never on the retiring worker's
            /// join. Only a successfully claimed result may be encoded or published.
            pub fn waitLatest(self: *Pool, session: *host.Session, a: j.A, wanted: host.demand.Request, detail: *?j.S, peer: ?transport.Connection) !j.V {
                const args = wanted.args;
                const gate = session.gate orelse return error.NoCoordinator;
                const space = try j.str(args, "space");
                gate.lockUncancelable(self.io);
                const epoch = if (session.spaces.contains(space)) session.frames.mark(space) else null;
                gate.unlock(self.io);
                const token = epoch orelse return error.MissingSpace;

                const task = try heap.create(Request);
                task.* = .{ .session = session, .op = "observe", .native = true, .external = true };
                defer task.release();
                task.args = try j.clone(task.arena.allocator(), args);
                try task.identify();
                // Channel numbers affect fairness only. Replacement always checks
                // the complete display position, never the hash.
                task.channel = wanted.channel(task.owner) | (1 << 63);
                {
                    self.mutex.lockUncancelable(self.io);
                    defer self.mutex.unlock(self.io);
                    try self.ensureWorkers();
                    var current = self.reads.first;
                    while (current) |prev| {
                        current = prev.next;
                        if (!prev.external or !wanted.sameTarget(.init(prev.args, .latest))) continue;
                        self.withdraw(prev);
                    }
                    if (self.reads.len >= read_limit) return error.ObservationQueueFull;
                    for (&self.slots) |*row| for (row) |*slot| {
                        const prev = slot.task orelse continue;
                        if (prev.external and !prev.ready.load(.acquire) and wanted.sameTarget(.init(prev.args, .latest)))
                            prev.cancelled.store(true, .release);
                    };
                    _ = task.refs.fetchAdd(1, .monotonic);
                    self.reads.append(task);
                    self.wake.broadcast(self.io);
                    // Other subscribers may wake this condition continuously.
                    // Their activity must not postpone the next disconnect probe.
                    const interval: std.Io.Timeout = .{ .duration = .{
                        .clock = .awake,
                        .raw = .fromMilliseconds(25),
                    } };
                    var probe = interval.toDeadline(self.io);
                    while (!task.ready.load(.acquire) and !task.cancelled.load(.acquire)) {
                        if (peer) |link| {
                            // A synchronous peer cannot notice a lost reader while
                            // dispatch is blocked. Probe only outstanding subscriptions;
                            // the producer never borrows a connection or its socket.
                            self.wake.waitTimeout(self.io, &self.mutex, probe) catch |err| {
                                if (err == error.Canceled or link.disconnected()) {
                                    self.withdraw(task);
                                    return error.Cancelled;
                                }
                                probe = interval.toDeadline(self.io);
                            };
                        } else self.wake.waitUncancelable(self.io, &self.mutex);
                    }
                    if (task.cancelled.load(.acquire)) return error.Superseded;
                    if (peer) |link| if (link.disconnected()) return error.Cancelled;
                }
                const value = task.result catch |err| {
                    if (task.detail) |text| detail.* = try a.dupe(u8, text);
                    return err;
                };
                // The task owns the drawing until delivery finishes. Copy only the
                // returned page out of that lease, never all the targets up front.
                const targets = j.get(value, "targets");
                var result = if (targets) |rows| blk: {
                    var rest = try j.copy(a, value);
                    _ = rest.object.orderedRemove("targets");
                    var reply = try j.clone(a, rest);
                    try reply.object.put(a, "targets", rows);
                    break :blk reply;
                } else try j.clone(a, value);
                try session.deliver(a, args, &result, &task.raw, token, detail);
                if (targets != null) {
                    const page = result.object.getPtr("targets").?;
                    page.* = try j.clone(a, page.*);
                }
                return result;
            }

            // For external requests the waking subscriber still owns a reference.
            // A running producer keeps its own reference through finish and join.
            fn withdraw(self: *Pool, task: *Request) void {
                task.cancelled.store(true, .release);
                if (self.reads.remove(task)) task.release();
                self.wake.broadcast(self.io);
            }

            pub fn forget(self: *Pool, task: *Request) void {
                self.mutex.lockUncancelable(self.io);
                task.subscribers -= 1;
                const last = task.subscribers == 0;
                if (last) task.cancelled.store(true, .release);
                const removed = last and self.queue(task).remove(task);
                if (last and !removed) self.wake.broadcast(self.io);
                self.mutex.unlock(self.io);
                if (removed) task.release();
            }

            /// Prefer a currently unserved observer. When all four readers are busy,
            /// leave the reserve available for a different view or a metadata read.
            fn readNext(self: *Pool, worker: usize) ?*Request {
                const interactive = worker == changing;
                const reserve = worker == 1;
                var general_free = false;
                if (interactive or reserve) for (self.active[2..changing], 2..) |reader, i| {
                    if (reader != null) continue;
                    for (&self.slots[i]) |*slot| if (slot.task == null) {
                        if (reserve) return null;
                        general_free = true;
                        break;
                    };
                };
                var best: ?*Request = null;
                var least: usize = self.active.len * capacity + 1;
                var node = self.reads.first;
                while (node) |item| : (node = item.next) {
                    if (interactive and item.channel == 0) continue;
                    var readers: usize = 0;
                    var occupied: usize = 0;
                    var draining: usize = 0;
                    for (&self.slots) |*row| for (row) |*slot| {
                        if (slot.task) |running| {
                            if (running.owner == item.owner) readers += 1;
                            if (item.channel != 0 and running.channel == item.channel) {
                                occupied += 1;
                                if (running.cancelled.load(.acquire)) draining += 1;
                            }
                        }
                    };
                    // Two superseded calls can still be draining the same view.
                    // Leave a final bounded turn for its newest sample, then
                    // coalesce further seeks until a slot is actually released.
                    if (occupied >= 2) {
                        if (!interactive or occupied != 2 or draining != 2) continue;
                    } else if (interactive and general_free) continue;
                    if (reserve and (item.retired != null or readers != 0 or self.slow[item.owner % self.slow.len] == item.owner)) continue;
                    if (readers < least) {
                        best = item;
                        least = readers;
                        if (least == 0) break;
                    }
                }
                if (best) |item| {
                    const removed = self.reads.remove(item);
                    std.debug.assert(removed);
                }
                return best;
            }

            fn pop(self: *Pool, index: usize, cursor: *usize) ?*Slot {
                self.mutex.lockUncancelable(self.io);
                defer self.mutex.unlock(self.io);
                while (true) {
                    // Resume signalled jobs first, round-robin within the thread.
                    var free: ?*Slot = null;
                    var occupied = false;
                    for (0..capacity) |k| {
                        const i = (cursor.* + k) % capacity;
                        const slot = &self.slots[index][i];
                        if (slot.task == null) {
                            if (free == null) free = slot;
                            continue;
                        }
                        occupied = true;
                        if (!slot.stack.runnable()) continue;
                        cursor.* = (i + 1) % capacity;
                        self.active[index] = slot.task;
                        return slot;
                    }
                    if (free) |slot| {
                        const next = if (index == changing) self.readNext(index) else self.commands.take() orelse (if (index != 0) self.readNext(index) else null);
                        if (next) |task| {
                            self.active[index] = task;
                            slot.task = task;
                            task.started.store(true, .release);
                            slot.started = std.Io.Timestamp.now(self.io, .awake);
                            if (index >= 2 and self.reads.first != null) self.wake.broadcast(self.io);
                            return slot;
                        }
                    }
                    if (self.quitting and !occupied) return null;
                    self.wake.waitUncancelable(self.io, &self.mutex);
                }
            }

            fn completed(self: *Pool, index: usize, job: *Slot) void {
                const elapsed = job.started.durationTo(std.Io.Timestamp.now(self.io, .awake)).toNanoseconds();
                self.mutex.lockUncancelable(self.io);
                defer self.mutex.unlock(self.io);
                const task = self.active[index].?;
                self.active[index] = null;
                job.task = null;
                if (j.eq(task.op, "observe") and !task.cancelled.load(.acquire)) {
                    const slot = &self.slow[task.owner % self.slow.len];
                    if (elapsed >= 40 * std.time.ns_per_ms) slot.* = task.owner else if (slot.* == task.owner) {
                        slot.* = null;
                    }
                }
                if (task.external or self.reads.first != null) self.wake.broadcast(self.io);
            }

            fn wakeWorker(ptr: *anyopaque) void {
                const self: *Pool = @ptrCast(@alignCast(ptr));
                self.mutex.lockUncancelable(self.io);
                self.wake.broadcast(self.io);
                self.mutex.unlock(self.io);
            }

            fn execute(ptr: *anyopaque) void {
                const task: *Request = @ptrCast(@alignCast(ptr));
                task.result = if (task.cancelled.load(.acquire)) error.Cancelled else if (j.eq(task.op, "organize.source") or j.eq(task.op, "organize.copy"))
                    task.session.organize(task.arena.allocator(), task.op, task.args, &task.detail, &task.cancelled)
                else
                    task.session.background(task.arena.allocator(), task.op, task.args, &task.detail, if (task.native) &task.raw else null, &task.cancelled);
                task.finish();
            }

            fn run(self: *Pool, index: usize) void {
                var cursor: usize = 0;
                while (self.pop(index, &cursor)) |slot| {
                    const task = slot.task.?;
                    if (task.retired) |*stream| {
                        if (Stream != void) stream.deinit();
                    } else {
                        // Commands (including third-party actions) can read the
                        // exact projection parked on this thread, just like views.
                        if (slot.stack.waiter == null) slot.stack.initTask(self, wakeWorker, task, execute) catch |err| {
                            task.result = err;
                            task.finish();
                            self.completed(index, slot);
                            task.release();
                            continue;
                        };
                        slot.stack.drive();
                        if (slot.stack.waiter != null) {
                            self.mutex.lockUncancelable(self.io);
                            self.active[index] = null;
                            self.wake.broadcast(self.io);
                            self.mutex.unlock(self.io);
                            continue;
                        }
                    }
                    self.completed(index, slot);
                    task.release();
                }
            }
        };

        pub const Request = struct {
            pub const Prepare = *const fn (*Request) anyerror!*const anyopaque;
            arena: std.heap.ArenaAllocator = .init(std.heap.page_allocator),
            next: ?*Request = null,
            refs: std.atomic.Value(usize) = .init(1),
            subscribers: usize = 1,
            owner: u64 = 0,
            external: bool = false,
            convert: ?host.media.storage.Convert = null,
            // Optional subscriber preparation runs on the observation worker,
            // after background() releases the session gate. Only the request
            // arena owns the returned value. It may never borrow a window.
            prepare_output: ?Prepare = null,
            prepared: ?*const anyopaque = null,
            channel: u64 = 0,
            identity: ?j.S = null,
            started: std.atomic.Value(bool) = .init(false),
            ready: std.atomic.Value(bool) = .init(false),
            cancelled: std.atomic.Value(bool) = .init(false),
            retired: ?Stream = null,
            session: *host.Session = undefined,
            op: j.S = "",
            native: bool = false,
            args: j.V = j.empty,
            result: anyerror!j.V = error.NotReady,
            detail: ?j.S = null,
            raw: host.media.Raw = .{},
            directory: ?host.frames_api.Directory = null,
            stamp: host.ReadStamp = .{},

            pub fn identify(self: *Request) !void {
                var h = std.hash.Wyhash.init(0);
                h.update(self.op);
                h.update(j.str(self.args, "space") catch "");
                if (j.get(self.args, "observer")) |observer| {
                    h.update(j.text(observer) catch "");
                } else if (j.get(self.args, "id")) |id| {
                    const n = j.number(id) catch 0;
                    h.update(std.mem.asBytes(&n));
                }
                self.owner = h.final();
                if (self.prepare_output != null or !j.eq(self.op, "observe") or j.get(self.args, "revision") == null) return;
                for ([_]j.S{ "editor", "viewId", "observer", "job", "preview" }) |key| if (j.get(self.args, key) != null) return;
                self.identity = try std.json.Stringify.valueAlloc(self.arena.allocator(), self.args, .{});
            }

            fn matches(self: *Request, other: *Request) bool {
                if (self.identity == null or self.native != other.native or self.session != other.session or
                    self.cancelled.load(.acquire) or self.ready.load(.acquire)) return false;
                return j.eq(self.identity.?, other.identity.?);
            }

            pub fn finish(self: *Request) void {
                defer self.ready.store(true, .release);
                const prepare = self.convert orelse return;
                if (self.cancelled.load(.acquire)) return;
                const result = self.result catch return;
                if (self.raw.original) |original| if (original.image) |*img| {
                    img.prepare(prepare) catch |err| {
                        self.result = err;
                        return;
                    };
                };
                if (self.raw.image) |*img| {
                    // Keep a compact, publication-ready snapshot with the image.
                    // A watch may be enabled long after this task has retired.
                    if (j.get(result, "targets")) |rows| {
                        self.directory = host.frames_api.Directory.pack(self.arena.allocator(), rows) catch |err| {
                            self.result = err;
                            return;
                        };
                    }
                    img.prepare(prepare) catch |err| {
                        self.result = err;
                        return;
                    };
                }
                if (self.prepare_output) |build| {
                    if (self.cancelled.load(.acquire)) return;
                    self.prepared = build(self) catch |err| {
                        self.result = err;
                        return;
                    };
                }
            }

            pub fn release(self: *Request) void {
                if (self.refs.fetchSub(1, .acq_rel) != 1) return;
                self.raw.deinit();
                self.stamp.deinit();
                self.arena.deinit();
                heap.destroy(self);
            }

            pub fn obsolete(self: *const Request) bool {
                _ = self.result catch |err| return switch (err) {
                    error.StaleInput, error.StaleRevision, error.Cancelled, error.Superseded => true,
                    else => false,
                };
                return false;
            }
        };
    };
}
