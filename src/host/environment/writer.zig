//! The background writer exclusively owns its pending snapshot, on-disk
//! digest ledger and last durable snapshot. Status is sampled under its lock.
const std = @import("std");
const A = std.mem.Allocator;
const Snapshot = @import("snapshot.zig").Snapshot;
const files = @import("files.zig");
const Ledger = files.Ledger;
const Disk = @import("assets.zig").Disk;
const Id = @import("../documents.zig").Id;

// The pending slot is bounded. Superseded revisions not yet being written
// can be dropped because every snapshot is a complete environment. An older
// write can never overtake a later one. No disk I/O runs under this lock.
pub const Writer = struct {
    dest: Disk,
    id: Id,
    ledger: Ledger,
    thread: std.Thread = undefined,
    mutex: std.Io.Mutex = .init,
    condition: std.Io.Condition = .init,
    durable: *Snapshot,
    pending: ?*Snapshot = null,
    writing: bool = false,
    failure: ?anyerror = null,
    stop: bool = false,

    pub fn create(a: A, dest: Disk, id: Id, ledger: Ledger, initial: *Snapshot) !*Writer {
        const w = try a.create(Writer);
        errdefer a.destroy(w);
        w.* = .{ .dest = dest, .id = id, .ledger = ledger, .durable = initial.retain() };
        errdefer w.durable.release();
        w.thread = try std.Thread.spawn(.{ .stack_size = 4 * 1024 * 1024 }, run, .{w});
        return w;
    }

    fn lock(w: *Writer) void {
        w.mutex.lockUncancelable(w.dest.io);
    }

    fn unlock(w: *Writer) void {
        w.mutex.unlock(w.dest.io);
    }

    pub fn enqueue(w: *Writer, snapshot: *Snapshot) void {
        w.lock();
        const obsolete = w.pending;
        w.pending = snapshot.retain();
        w.condition.signal(w.dest.io);
        w.unlock();
        if (obsolete) |old| old.release();
    }

    pub const Status = struct {
        revision: i64,
        failure: ?anyerror,
    };

    pub fn status(w: *Writer) Status {
        w.lock();
        defer w.unlock();
        return .{ .revision = w.durable.revision(), .failure = w.failure };
    }

    fn run(w: *Writer) void {
        w.lock();
        defer w.unlock();
        while (!w.stop) {
            const next = w.pending orelse {
                w.condition.waitUncancelable(w.dest.io, &w.mutex);
                continue;
            };
            w.pending = null;
            w.writing = true;
            const before = w.durable;
            w.unlock();
            const result = files.persist(next, w.dest, &w.id, before, &w.ledger);
            w.lock();
            w.writing = false;
            if (result) |_| {
                w.durable = next;
                w.failure = null;
            } else |err| w.failure = err;
            w.condition.broadcast(w.dest.io);
            w.unlock();
            if (result) |_| before.release() else |_| next.release();
            w.lock();
        }
    }

    pub fn flush(w: *Writer, head: *Snapshot) !void {
        w.lock();
        defer w.unlock();
        if (w.durable == head) return;
        if (w.pending == null and !w.writing) {
            // A failed write leaves the in-memory revision available for retry.
            w.pending = head.retain();
            w.condition.signal(w.dest.io);
        }
        while (w.pending != null or w.writing)
            w.condition.waitUncancelable(w.dest.io, &w.mutex);
        if (w.failure) |err| return err;
        std.debug.assert(w.durable == head);
    }

    pub fn destroy(w: *Writer, a: A) void {
        w.lock();
        w.stop = true;
        w.condition.signal(w.dest.io);
        w.unlock();
        w.thread.join();
        w.durable.release();
        w.ledger.deinit(files.heap);
        a.destroy(w);
    }
};
