//! One control thread submits immutable revisions. A dedicated producer
//! replenishes PCM at a low-water mark, independent of UI or MCP traffic.
//! The device callback owns the content clock and never enters the graph.
const std = @import("std");
const j = @import("../values.zig");
const merge = @import("../editing/merge.zig");
const renderer = @import("render_audio.zig");
const output_device = @import("../platform/audio_output.zig");
const OutputService = output_device.Service;
const heap = std.heap.c_allocator;
const Counter = std.atomic.Value(u64);
const Position = std.atomic.Value(i64);
const Snapshot = renderer.Snapshot;
const Registry = renderer.Registry;

pub const players = @import("player_choice.zig");
pub const rate = renderer.rate;
pub const Frame = renderer.Frame;
pub const Monitor = renderer.Monitor;
pub const frameAt = renderer.frameAt;
pub const readAudio = renderer.readAudio;
pub const audioRequest = renderer.audioRequest;
pub const sound = renderer.sound;
pub const decode = renderer.decode;
pub const window = 3072; // 64 ms per render. Edits can replace unplayed windows.
pub const fade_frames = 256; // 5 1/3 ms at 48 kHz. Monitor-only, no latency shift.
const capacity = 8;
const low_water = 2 * window;
const high_water = 3 * window;

pub fn now(io: std.Io) u64 {
    return @intCast(std.Io.Timestamp.now(io, .awake).toNanoseconds());
}

pub const Stats = struct {
    content_frame: i64 = 0,
    output_frames: u64 = 0,
    length_frames: ?u64 = null,
    consumed_frames: u64 = 0,
    completed_ns: ?u64 = null,
    callbacks: u64 = 0,
    underruns: u64 = 0,
    missing_frames: u64 = 0,
    max_gap_frames: u64 = 0,
    max_callback_ns: u64 = 0,
    max_pump_ns: u64 = 0,
    max_render_ns: u64 = 0,
    producer_ns: ?u64 = null,
    first_render_ns: ?u64 = null,
    first_block_ns: ?u64 = null,
    started_ns: u64 = 0,
    device_generation: ?u64 = null,
    device_reused: bool = false,
    device_attached_ns: ?u64 = null,
    stopped_ns: ?u64 = null,
    first_callback_ns: ?u64 = null,
    first_signal_ns: ?u64 = null,
    first_update_ns: ?u64 = null,
    first_update_frame: ?u64 = null,
    first_blend_frames: u64 = 0,
    peak: f32 = 0,
    checksum: u64 = 0,
    blocks: u64 = 0,
    switches: u64 = 0,
    skipped_updates: u64 = 0,
    queued_frames: u64 = 0,

    pub const Waiting = enum { firstBlock, device, firstCallback };

    pub fn waitingFor(r: Stats) Waiting {
        if (r.first_block_ns == null) return .firstBlock;
        if (r.device_attached_ns == null) return .device;
        return .firstCallback;
    }
};

pub fn lengthFrames(n: i64) !u32 {
    if (n <= 0 or n > std.math.maxInt(i32)) return error.InvalidPlaybackLength;
    return @intCast(n);
}

const absent = std.math.maxInt(u64);
fn optional(n: u64) ?u64 {
    return if (n == absent) null else n;
}

// One-shot offsets from started_ns. Device setup and first render overlap.
// Read the dependent events first so a live report that sees a completed
// stage also contains its beginning. None of these are callback writes.
const Startup = struct {
    stopped_ns: Counter = .init(absent),
    device_attached_ns: Counter = .init(absent),
    device_generation: Counter = .init(absent),
    first_block_ns: Counter = .init(absent),
    first_render_ns: Counter = .init(absent),
    producer_ns: Counter = .init(absent),

    fn read(s: *const Startup, result: *Stats) void {
        inline for (@typeInfo(Startup).@"struct".field_names) |key| {
            @field(result, key) = optional(@field(s, key).load(.acquire));
        }
    }
};

// The device and producer write disjoint counters. Readers can sample them
// without taking either thread's locks or reading ring slots being recycled.
const Meter = struct {
    // An odd number marks an in-progress publication. The callback writes
    // straight through. Only a concurrent status reader ever retries.
    sequence: Counter = .init(0),
    content_frame: Position = .init(0),
    output_frames: Counter = .init(0),
    completed_ns: Counter = .init(absent),
    callbacks: Counter = .init(0),
    underruns: Counter = .init(0),
    missing_frames: Counter = .init(0),
    max_gap_frames: Counter = .init(0),
    max_callback_ns: Counter = .init(0),
    first_callback_ns: Counter = .init(absent),
    first_signal_ns: Counter = .init(absent),
    first_update_ns: Counter = .init(absent),
    first_update_frame: Counter = .init(absent),
    first_blend_frames: Counter = .init(0),
    peak: std.atomic.Value(u32) = .init(0),
    checksum: Counter = .init(0),

    fn publish(m: *Meter, r: Stats) void {
        m.sequence.store(2 * r.callbacks - 1, .release);
        inline for (@typeInfo(Meter).@"struct".field_names) |key| {
            if (comptime !@hasField(Stats, key)) continue;
            const v = @field(r, key);
            @field(m, key).store(switch (@TypeOf(v)) {
                ?u64 => v orelse absent,
                f32 => @bitCast(v),
                else => v,
            }, .release);
        }
        m.sequence.store(2 * r.callbacks, .release);
    }

    fn read(m: *const Meter) Stats {
        while (true) {
            const sequence = m.sequence.load(.acquire);
            if (sequence & 1 != 0) continue;
            var r = Stats{};
            inline for (@typeInfo(Meter).@"struct".field_names) |key| {
                if (comptime !@hasField(Stats, key)) continue;
                const v = @field(m, key).load(.acquire);
                @field(r, key) = switch (@FieldType(Stats, key)) {
                    ?u64 => optional(v),
                    f32 => @bitCast(v),
                    else => v,
                };
            }
            if (m.sequence.load(.acquire) == sequence) return r;
        }
    }
};

const Block = struct {
    first: i64,
    valid_from: u64,
    seek: u64,
    blend_frames: usize,
    samples: [window]Frame,
};

// A device pull must take either the entire preceding block sequence or
// the replacement starting at its exact cursor. Keep a callback serial and
// the sequence number in one word so a producer can reject a race without
// ever asking the device to retry. Only the producer writes PCM.
const Tail = struct {
    word: Counter = .init(0),
    const epoch = @as(u64, 1) << 40;
    const mask = epoch - 1;

    pub fn load(tail: *const Tail, comptime order: std.builtin.AtomicOrder) u64 {
        return tail.word.load(order) & mask;
    }

    pub fn publish(tail: *Tail) void {
        _ = tail.word.fetchAdd(1, .release);
    }
};

pub const Queue = struct {
    io: std.Io,
    started_ns: u64,
    startup: Startup = .{},
    device_reused: std.atomic.Value(bool) = .init(false),
    meter: bool = false,
    silent: bool = false,
    // Exclusive content boundary. Only fixed auditions have one. No wall
    // clock deadline or GUI stop request participates in this decision.
    end_frame: ?i64 = null,
    // One cancellation flag for device startup, future pulls, and all
    // in-flight work on this stream, including instance construction.
    halted: std.atomic.Value(bool) = .init(false),
    blocks: [capacity]Block = undefined,
    head: Counter = .init(0),
    tail: Tail = .{},
    position: Position = .init(0),
    applied_seek: Counter = .init(0),
    live: Meter = .{},
    // Private to the callback.
    report: Stats = .{},
    gap: u64 = 0,

    pub fn mark(q: *Queue, stamp: *Counter) void {
        stamp.store(now(q.io) - q.started_ns, .release);
    }

    pub fn block(q: *Queue, index: u64) *Block {
        return &q.blocks[index % capacity];
    }

    fn blockEnd(q: *const Queue, first: i64) i64 {
        return @min(first + window, q.end_frame orelse std.math.maxInt(i64));
    }

    // Only the producer can see [tail, last] until the whole run is ready.
    // Keep the old PCM audible while the new run is below low water, but
    // never wait for more when it already reaches the end of the old run.
    // False leaves the tail unchanged so the producer can extend or retry.
    pub fn publishEdit(q: *Queue, last: u64, previous: u64) bool {
        const tail = q.tail.load(.monotonic);
        const count = last + 1 - tail;
        const first = q.block(tail);
        const end = q.blockEnd(q.block(last).first);
        while (!q.halted.load(.acquire)) {
            const ticket = q.tail.word.load(.acquire);
            if (ticket & Tail.epoch != 0) {
                std.atomic.spinLoopHint();
                continue;
            }
            const at = q.position.load(.acquire);
            if (at < first.first or first.seek != q.applied_seek.load(.acquire)) {
                // A pending seek takes precedence over the edit fade.
                if (q.tail.word.cmpxchgStrong(ticket, ticket + count, .release, .monotonic) == null) return true;
                continue;
            }
            const start = @max(previous, q.head.load(.acquire));
            if (at >= end) return false;
            if (start < tail and end - at < low_water and end < q.blockEnd(q.block(tail - 1).first)) return false;

            // Either side of the fade can straddle a slot. Late blocks
            // never shift content time, even if the first one expired.
            const offset: usize = @intCast(at - first.first);
            const b = q.block(tail + offset / window);
            const possible: usize = @intCast(@min(fade_frames, end - at));
            var saved: [fade_frames]Frame = undefined;
            var older: [fade_frames]Frame = undefined;
            var n: usize = 0;
            for (start..tail) |i| {
                const old = q.block(i);
                const cursor = at + @as(i64, @intCast(n));
                if (old.seek != b.seek or cursor < old.first) break;
                if (cursor >= old.first + window) continue;
                const from: usize = @intCast(cursor - old.first);
                const len = @min(possible - n, window - from);
                @memcpy(older[n..][0..len], old.samples[from..][0..len]);
                n += len;
                if (n == possible) break;
            }
            const mixed = n -| 1; // The last frame stays entirely new.
            for (0..mixed) |i| {
                const pair = q.editSample(tail, offset + i);
                saved[i] = pair.*;
                const weight: f64 = @as(f64, @floatFromInt(i + 1)) / @as(f64, @floatFromInt(n));
                inline for (0..2) |ch| {
                    const old = older[i][ch];
                    if (pair[ch] != old) pair[ch] = @floatCast((1 - weight) * old + weight * pair[ch]);
                }
            }
            b.blend_frames = if (mixed == 0) 0 else n;
            if (q.tail.word.cmpxchgStrong(ticket, ticket + count, .release, .monotonic) == null) return true;
            // The device moved while preparing. Retry at the new cursor
            // without rendering the whole plugin graph a second time.
            for (0..mixed) |i| q.editSample(tail, offset + i).* = saved[i];
            b.blend_frames = 0;
        }
        return false;
    }

    fn editSample(q: *Queue, tail: u64, offset: usize) *Frame {
        return &q.block(tail + offset / window).samples[offset % window];
    }

    /// A seek becomes effective exactly on the first consumed new sample.
    /// An edit preserves the clock, skipping samples that finished too late.
    /// Missing intervals advance the continuous clock. Fixed auditions
    /// resume at the first missing sample when the producer catches up.
    pub fn pull(q: *Queue, out: []Frame) void {
        q.transfer(out, false);
    }

    /// Contribute to a device-owned buffer. Padding, muted or unavailable
    /// samples must not replace samples another port has contributed.
    pub fn mixInto(q: *Queue, out: []Frame) void {
        q.transfer(out, true);
    }

    fn transfer(q: *Queue, out: []Frame, comptime mix: bool) void {
        const begin = now(q.io);
        // Once admitted, this callback owns its samples and receipt.
        // Detach quiesces this reader and admits no further pulls.
        if (q.halted.load(.acquire)) {
            if (!mix) @memset(out, .{ 0, 0 });
            return;
        }
        const r = &q.report;
        r.callbacks += 1;
        const tail = q.tail.word.fetchAdd(Tail.epoch, .acquire) & Tail.mask;
        var head = q.head.load(.monotonic);
        if (head < tail) head = @max(head, q.block(tail - 1).valid_from);
        var at = q.position.load(.monotonic);
        const requested = if (q.end_frame) |end| @min(out.len, @as(usize, @intCast(end - at))) else out.len;
        var seek = q.applied_seek.load(.monotonic);
        var done: usize = 0;
        while (head < tail and done < requested) {
            const b = q.block(head);
            if (seek != b.seek) {
                at = b.first;
                seek = b.seek;
            }
            if (at < b.first) break;
            const skip: usize = @intCast(at - b.first);
            if (skip < window) {
                const count = @min(requested - done, window - skip);
                const samples = b.samples[skip..][0..count];
                const dst = out[done..][0..count];
                if (!q.silent) {
                    if (mix) {
                        for (dst, samples) |*pair, sample| {
                            pair[0] += sample[0];
                            pair[1] += sample[1];
                        }
                    } else @memcpy(dst, samples);
                }
                // Read this port before releasing the source slot. The
                // destination may already include several other streams.
                if (q.meter) {
                    for (samples) |pair| {
                        for (pair) |sample| {
                            r.peak = @max(r.peak, @abs(sample));
                            r.checksum = r.checksum *% 16777619 +% @as(u32, @bitCast(sample));
                        }
                    }
                }
                if (b.valid_from != 0 and r.first_update_frame == null) {
                    r.first_update_frame = r.output_frames + done;
                    r.first_update_ns = begin - q.started_ns;
                    r.first_blend_frames = b.blend_frames;
                }
                done += count;
                at += @intCast(count);
                if (skip + count < window) break;
            }
            head += 1;
        }
        if (done != 0) {
            q.gap = 0;
            if (r.first_callback_ns == null) r.first_callback_ns = begin - q.started_ns;
        }
        if (!mix) @memset(out[if (q.silent) 0 else done..], .{ 0, 0 });
        if (q.end_frame == at) {
            // The rest of the hardware buffer belongs to other ports. Its
            // padding is neither stream output nor an underrun.
            r.completed_ns = begin - q.started_ns;
        } else if (done < out.len) {
            const lost = out.len - done;
            r.underruns += 1;
            r.missing_frames += lost;
            q.gap += lost;
            r.max_gap_frames = @max(r.max_gap_frames, q.gap);
            if (q.end_frame == null) at += @intCast(lost);
        }
        r.content_frame = at;
        q.position.store(at, .release);
        q.applied_seek.store(seek, .release);
        q.head.store(head, .release);
        _ = q.tail.word.fetchAdd(Tail.epoch, .release);
        const delivered = if (r.completed_ns != null) done else out.len;
        if (q.meter) {
            // A gap contributes two zero samples per frame to this
            // stream's receipt. Padding beyond a fixed end contributes none.
            for (done..delivered) |_| r.checksum = r.checksum *% 16777619 *% 16777619;
            if (r.peak > 0 and r.first_signal_ns == null) r.first_signal_ns = begin - q.started_ns;
        }
        r.output_frames += delivered;
        r.max_callback_ns = @max(r.max_callback_ns, now(q.io) - begin);
        q.live.publish(r.*);
        // An edit can still be rendering when the queued tail finishes.
        if (r.completed_ns != null) q.halted.store(true, .release);
    }
};

/// The default uses the runtime's shared output. A custom driver can
/// replace it for probes with their own clock, including on other OSes.
/// Split drivers can prepare concurrently with rendering. They must not
/// call pull before start. Combined drivers open only with PCM published.
/// close must quiesce callbacks and accept an opened but unstarted device.
/// Desktop drivers outlive asynchronous stop, including any context they
/// borrow. A test driver can drain the hub before freeing that context.
pub const Output = struct {
    context: ?*anyopaque = null,
    open: ?*const fn (?*anyopaque, *Queue) anyerror!*anyopaque = null,
    start: ?*const fn (*anyopaque) anyerror!void = null,
    close: ?*const fn (*anyopaque) void = null,
};

// Owned by the producer for one run. A stop or a failed render can leave
// open in flight. Join it before closing the unit or releasing its Queue.
const Device = struct {
    driver: Output,
    service: ?*OutputService,
    q: *Queue,
    opening: ?std.Thread = null,
    handle: ?*anyopaque = null,
    failure: ?anyerror = null,

    fn open(d: *Device) void {
        if (d.q.halted.load(.acquire)) return;
        d.handle = d.driver.open.?(d.driver.context, d.q) catch |err| {
            d.failure = err;
            return;
        };
    }

    fn join(d: *Device) void {
        if (d.opening) |thread| {
            thread.join();
            d.opening = null;
        }
    }

    fn prepare(d: *Device) !void {
        if (d.service) |s| return s.reserve(d.q);
        // A split probe may prepare in parallel. Fall back to opening
        // on this producer if its helper thread cannot be created.
        if (d.driver.start != null) d.opening = std.Thread.spawn(.{}, Device.open, .{d}) catch null;
    }

    fn wait(d: *Device) !void {
        if (d.service) |s| return s.wait(d.q);
        d.join();
        if (d.failure) |err| return err;
    }

    fn start(d: *Device) !void {
        if (d.service) |s| return s.attach(d.q);
        if (d.handle == null) d.open();
        if (d.q.halted.load(.acquire)) return;
        if (d.failure) |err| return err;
        d.q.mark(&d.q.startup.device_attached_ns);
        if (d.driver.start) |activate| try activate(d.handle.?);
    }

    fn close(d: *Device) void {
        if (d.service) |s| return s.detach(d.q);
        d.join();
        if (d.handle) |handle| d.driver.close.?(handle);
    }
};

// The command and the worker each keep the latest version they have seen.
// No request arena or live view survives into an audio render.
const MonitorSnapshot = struct {
    refs: std.atomic.Value(u32) = .init(1),
    arena: std.heap.ArenaAllocator = .init(heap),
    value: Monitor,

    fn create(source: Monitor) !*MonitorSnapshot {
        const s = try heap.create(MonitorSnapshot);
        errdefer heap.destroy(s);
        s.* = .{ .value = undefined };
        errdefer s.arena.deinit();
        const a = s.arena.allocator();
        s.value = .{ .editor = try a.dupe(u8, source.editor), .view = try j.clone(a, source.view) };
        return s;
    }

    fn retain(s: *MonitorSnapshot) *MonitorSnapshot {
        _ = s.refs.fetchAdd(1, .monotonic);
        return s;
    }

    fn release(s: *MonitorSnapshot) void {
        if (s.refs.fetchSub(1, .acq_rel) != 1) return;
        s.arena.deinit();
        heap.destroy(s);
    }
};

// A bounded mailbox coalesces scrubbing and rapid editing independently.
// An intervening edit cannot discard a pending seek or player change.
const Change = struct {
    snapshot: ?*Snapshot = null,
    monitor: ?*MonitorSnapshot = null,
    registry: ?*Registry = null,
    seek: ?i64 = null,

    fn discard(c: Change) void {
        if (c.snapshot) |s| s.release();
        if (c.monitor) |m| m.release();
        if (c.registry) |r| r.destroy();
    }
};

/// A shared session may stop a stream while a plugin is inside ct_render.
/// Workers own their registry and snapshot until their last reference goes
/// away. Only process shutdown waits for them, never an editing transaction.
pub const Producers = struct {
    io: ?std.Io = null,
    mutex: std.Io.Mutex = .init,
    empty: std.Io.Condition = .init,
    count: u32 = 0,

    fn reserve(self: *Producers, io: std.Io) !void {
        self.mutex.lockUncancelable(io);
        defer self.mutex.unlock(io);
        if (self.count == output_device.max_streams) return error.TooManyPlaybacks;
        if (self.io == null) self.io = io;
        self.count += 1;
    }

    fn finish(self: *Producers, io: std.Io) void {
        self.mutex.lockUncancelable(io);
        defer self.mutex.unlock(io);
        self.count -= 1;
        if (self.count == 0) self.empty.signal(io);
    }

    pub fn drain(self: *Producers) void {
        const io = self.io orelse return;
        self.mutex.lockUncancelable(io);
        defer self.mutex.unlock(io);
        while (self.count != 0) self.empty.waitUncancelable(io, &self.mutex);
    }
};

const Worker = struct {
    q: Queue,
    id: i64,
    snapshot: *Snapshot,
    monitor: ?*MonitorSnapshot = null,
    registry: *Registry,
    thread: ?std.Thread = null,
    producers: ?*Producers = null,
    refs: std.atomic.Value(u32) = .init(1),
    driver: Output,
    service: ?*OutputService,
    mutex: std.Io.Mutex = .init,
    pending: Change = .{},
    wake: std.Io.Event = .unset,
    ready: std.Io.Event = .unset,
    failed: std.atomic.Value(bool) = .init(false),
    failure: ?anyerror = null,
    diagnostic: j.S = "",
    max_render_ns: Counter = .init(0),
    switches: Counter = .init(0),
    skipped_updates: Counter = .init(0),
    queued_frames: Counter = .init(0),
    rendering_revision: Position = .init(0),

    // Private to the producer. The callback cannot access a plugin, graph,
    // allocator, read set, condition variable or control queue.
    state: renderer.State = .{},
    evidence: [capacity]renderer.Evidence = @splat(.{}),
    scratch: std.heap.ArenaAllocator = .init(heap),
    detail: ?j.S = null,
    seek_serial: u64 = 0,
    seek_frame: i64,
    valid_from: u64 = 0,
    scheduled: i64,
    replace: bool = false,
    blend: bool = false,

    fn retain(w: *Worker) *Worker {
        _ = w.refs.fetchAdd(1, .monotonic);
        return w;
    }

    fn release(w: *Worker) void {
        if (w.refs.fetchSub(1, .acq_rel) != 1) return;
        const producers = w.producers;
        const io = w.q.io;
        w.pending.discard();
        w.snapshot.release();
        if (w.monitor) |m| m.release();
        for (&w.evidence) |*e| e.deinit();
        w.scratch.deinit();
        w.registry.destroy();
        heap.free(w.diagnostic);
        heap.destroy(w);
        if (producers) |group| group.finish(io);
    }

    fn send(w: *Worker, change: Change) void {
        var old: Change = .{};
        w.mutex.lockUncancelable(w.q.io);
        if (change.snapshot) |s| {
            old.snapshot = w.pending.snapshot;
            w.pending.snapshot = s;
        }
        if (change.monitor) |m| {
            old.monitor = w.pending.monitor;
            w.pending.monitor = m;
        }
        if (change.registry) |r| {
            old.registry = w.pending.registry;
            w.pending.registry = r;
        }
        if (change.seek) |target| w.pending.seek = target;
        w.mutex.unlock(w.q.io);
        w.wake.set(w.q.io);
        old.discard();
    }

    fn take(w: *Worker, finish_edit: bool) Change {
        w.mutex.lockUncancelable(w.q.io);
        defer w.mutex.unlock(w.q.io);
        // A continuous drag must not discard every partially rendered edit
        // until the device runs dry. Seeks and player changes still preempt.
        if (finish_edit and w.pending.seek == null and w.pending.registry == null) return .{};
        const change = w.pending;
        w.pending = .{};
        return change;
    }

    fn apply(w: *Worker, change: Change) !void {
        errdefer change.discard();
        if (change.seek) |frame| {
            w.seek_serial += 1;
            w.seek_frame = frame;
            w.replace = true;
            w.blend = false;
        }
        if (change.registry) |next| {
            if (!j.eq(next.player, w.registry.player)) {
                w.replace = true;
                w.blend = false;
            }
        }
        if (change.snapshot == null and change.registry == null and change.monitor == null) return;
        // A view-only edit can change every queued sample at the same
        // revision. A simultaneous seek still wins over the edit fade.
        if (change.monitor) |next| {
            if (!w.replace and !merge.equal(w.monitor.?.value.view, next.value.view)) {
                w.replace = true;
                w.blend = true;
            }
        }
        // Resource destructors belong to the old registry. A mere revision
        // change may keep state, provided its whole read history agrees.
        if (change.registry != null) {
            w.state.clear();
        } else if (change.snapshot) |next| {
            _ = w.scratch.reset(.retain_capacity);
            try w.state.rebase(w.scratch.allocator(), next);
        }
        const start = @max(w.q.head.load(.acquire), w.valid_from);
        const end = w.q.tail.load(.monotonic);
        if (change.snapshot) |snapshot| {
            if (!w.replace) {
                // A dynamic source may read different fields in each window.
                // Check all unconsumed blocks, never just the last request.
                for (start..end) |index| {
                    const e = &w.evidence[index % capacity];
                    _ = w.scratch.reset(.retain_capacity);
                    if (!try e.matches(w.scratch.allocator(), snapshot.value)) {
                        w.replace = true;
                        w.blend = true;
                        break;
                    }
                }
            }
            if (!w.replace) {
                // Keep the PCM but always use the new graph for future reads.
                // Otherwise a previously unused input could remain stale.
                for (start..end) |index| {
                    const reads = w.evidence[index % capacity].reads();
                    reads.base = snapshot.value;
                    reads.pinned = snapshot;
                }
                _ = w.skipped_updates.fetchAdd(1, .monotonic);
            }
            w.snapshot.release();
            w.snapshot = snapshot;
            if (!w.replace) w.rendering_revision.store(snapshot.value.object.get("revision").?.integer, .release);
        }
        if (change.registry) |registry| {
            // Coalesced player changes can end at the original player with
            // a fresh registry, even when no environment edit was received.
            if (!w.replace) {
                for (start..end) |index| w.evidence[index % capacity].reads().modules = &registry.modules;
            }
            w.registry.destroy();
            w.registry = registry;
        }
        if (change.monitor) |m| {
            w.monitor.?.release();
            w.monitor = m;
        }
    }

    fn produce(w: *Worker, device: *Device) !void {
        try device.prepare();
        const q = &w.q;
        var filling = true;
        var retried = false;
        var staged: u64 = 0;
        var first_render = true;
        var first_block = true;
        while (!q.halted.load(.acquire)) {
            w.wake.reset();
            w.detail = null;
            const tail = q.tail.load(.monotonic);
            // An expired run cannot finish, so let pending edits through
            // before retrying at the current clock with the warmed state.
            const cursor = q.position.load(.acquire);
            if (q.end_frame == cursor) break;
            if (staged != 0 and q.blockEnd(q.block(tail + staged - 1).first) <= cursor) staged = 0;
            const change = w.take(staged != 0 and w.scheduled <= cursor + low_water);
            if (change.seek != null or change.snapshot != null or change.monitor != null or change.registry != null) staged = 0;
            try w.apply(change);
            const pos = if (q.applied_seek.load(.acquire) == w.seek_serial) q.position.load(.acquire) else w.seek_frame;
            const queued: u64 = if (w.scheduled < pos or (w.replace and !w.blend)) 0 else @intCast(w.scheduled - pos);
            w.queued_frames.store(queued, .monotonic);
            const ahead = if (w.replace) 0 else queued;
            const index = tail + staged;
            const first = if (staged != 0) q.block(index - 1).first + window else if (w.replace) pos else @max(pos, w.scheduled);
            if (q.end_frame == pos) break;
            if (ahead <= low_water) filling = true;
            if (ahead >= high_water) filling = false;
            // Keep a queued tail editable until consumed, but never request
            // a sample outside the explicit range, including its last block.
            const at_end = q.end_frame == first;
            if (at_end or !filling or index - q.head.load(.acquire) == capacity) {
                // Sleep until near the low-water mark. Edits and shutdown
                // wake immediately. The audio callback never has to signal.
                const sleep_frames = if (at_end) ahead else ahead -| low_water;
                const delay: i64 = @intCast(std.math.clamp(sleep_frames * 1000 / rate, 2, 20));
                if (q.halted.load(.acquire)) break;
                w.wake.waitTimeout(q.io, .{ .duration = .{ .clock = .awake, .raw = .fromMilliseconds(delay) } }) catch |err| switch (err) {
                    error.Timeout => {},
                    else => return err,
                };
                continue;
            }
            const begin = now(q.io);
            if (first_render) {
                q.startup.first_render_ns.store(begin - q.started_ns, .release);
                first_render = false;
            }
            const b = q.block(index);
            b.first = first;
            b.seek = w.seek_serial;
            b.valid_from = if (w.replace) tail else w.valid_from;
            b.blend_frames = 0;
            _ = w.scratch.reset(.retain_capacity);
            const e = &w.evidence[index % capacity];
            const monitor = if (w.monitor) |m| m.value else null;
            const end = q.blockEnd(first);
            e.render(&w.state, w.scratch.allocator(), w.registry, w.snapshot, monitor, w.id, first, b.samples[0..@intCast(end - first)], &w.detail, &q.halted) catch |err| {
                if (q.halted.load(.acquire)) break;
                return err;
            };
            const duration = now(q.io) - begin;
            _ = w.max_render_ns.fetchMax(duration, .monotonic);
            if (q.halted.load(.acquire) or q.end_frame == q.position.load(.acquire)) break;
            if (first_block) {
                q.mark(&q.startup.first_block_ns);
                first_block = false;
                try device.wait();
                if (q.halted.load(.acquire)) break;
            }
            // Opening a device and linking a cold plugin can both outlast
            // a scrub. Drain queued changes before publishing audible PCM.
            if (tail == 0 and w.wake.isSet()) continue;
            if (w.blend) {
                if (!q.publishEdit(index, w.valid_from)) {
                    staged += 1;
                    continue;
                }
                staged = 0;
                w.blend = false;
            } else {
                if (w.replace and q.applied_seek.load(.acquire) == b.seek) {
                    // A player change is a hard cut. Retry a nearly expired
                    // first block just once to avoid starving a slow source.
                    const live = q.position.load(.acquire);
                    const left = end - live;
                    if (left <= 0 or (!retried and left < window / 4 and w.scheduled > live)) {
                        retried = true;
                        continue;
                    }
                }
                q.tail.publish();
            }
            retried = false;
            w.scheduled = end;
            w.valid_from = b.valid_from;
            if (w.replace) {
                w.replace = false;
                _ = w.switches.fetchAdd(1, .monotonic);
            }
            w.rendering_revision.store(w.snapshot.value.object.get("revision").?.integer, .release);
            if (tail == 0) {
                try device.start();
                w.ready.set(q.io);
            }
        }
    }

    fn run(w: *Worker) void {
        defer if (w.producers != null) w.release();
        defer w.state.clear();
        w.q.mark(&w.q.startup.producer_ns);
        var device: Device = .{ .driver = w.driver, .service = w.service, .q = &w.q };
        defer device.close();
        w.produce(&device) catch |err| {
            w.q.halted.store(true, .release);
            w.failure = err;
            const diagnostic = w.detail orelse w.registry.modules.diagnostic;
            w.diagnostic = heap.dupe(u8, diagnostic) catch "";
            w.failed.store(true, .release);
            w.ready.set(w.q.io);
        };
    }
};

pub const Playback = struct {
    pub const Phase = enum { preparing, playing, completed, stopped, failed };
    output: ?Output = if (@import("builtin").os.tag == .macos) .{} else null,
    meter: bool = false,
    silent: bool = false,
    async_start: bool = false,
    length_frames: ?u32 = null,
    queue: ?*Queue = null,
    worker: ?*Worker = null,
    snapshot: ?*Snapshot = null,
    monitor: ?*MonitorSnapshot = null,
    owner: ?*anyopaque = null,
    draft: bool = false,
    space: j.S = "",
    player: j.S = "",
    id: i64 = 0,
    revision: i64 = 0,
    anchor: i64 = 0,
    started_ns: u64 = 0,
    max_pump_ns: u64 = 0,
    stopped_revision: i64 = 0,
    failure: ?anyerror = null,
    diagnostic: j.S = "",
    last: Stats = .{},

    pub fn deinit(p: *Playback) void {
        p.stop();
        heap.free(p.space);
        heap.free(p.player);
        heap.free(p.diagnostic);
        p.* = .{ .output = p.output, .meter = p.meter, .silent = p.silent, .async_start = p.async_start, .length_frames = p.length_frames };
    }

    pub fn completed(p: *const Playback) bool {
        if (p.length_frames == null) return false;
        return if (p.queue) |q| q.live.completed_ns.load(.acquire) != absent else p.last.completed_ns != null;
    }

    pub fn stop(p: *Playback) void {
        const w = p.worker orelse return;
        w.q.halted.store(true, .release);
        const stopped_ns = now(w.q.io) - w.q.started_ns;
        if (w.service) |s| s.detach(&w.q);
        w.wake.set(w.q.io);
        w.ready.set(w.q.io);
        if (w.thread) |thread| {
            // Standalone callers may supply a stack-owned output driver.
            thread.join();
        }
        // The last in-flight callback can have finished the range. Only
        // publish a manual stop if the settled meter did not reach its end.
        if (!p.completed()) w.q.startup.stopped_ns.store(stopped_ns, .release);
        p.stopped_revision = w.rendering_revision.load(.acquire);
        p.last = p.stats();
        if (w.failed.load(.acquire)) {
            p.failure = w.failure;
            p.diagnostic = heap.dupe(u8, w.diagnostic) catch "";
        }
        w.release();
        p.snapshot.?.release();
        p.snapshot = null;
        if (p.monitor) |m| m.release();
        p.monitor = null;
        p.owner = null;
        p.worker = null;
        p.queue = null;
    }

    /// Only this worker reference crosses the unlock. Its Stream and
    /// Playback may be destroyed or replaced while the caller is waiting.
    pub fn waitReady(p: *Playback, io: std.Io, gate: *std.Io.Mutex) void {
        const w = p.worker.?.retain();
        gate.unlock(io);
        defer gate.lockUncancelable(io);
        defer w.release();
        w.ready.waitUncancelable(io);
    }

    pub fn stats(p: *const Playback) Stats {
        const w = p.worker orelse return p.last;
        var result = w.q.live.read();
        w.q.startup.read(&result);
        result.length_frames = if (p.length_frames) |length| length else null;
        result.consumed_frames = result.output_frames - result.missing_frames;
        result.started_ns = w.q.started_ns;
        result.device_reused = w.q.device_reused.load(.acquire);
        result.max_pump_ns = p.max_pump_ns;
        result.max_render_ns = w.max_render_ns.load(.monotonic);
        result.blocks = w.q.tail.load(.acquire);
        result.switches = w.switches.load(.monotonic);
        result.skipped_updates = w.skipped_updates.load(.monotonic);
        result.queued_frames = if (result.completed_ns != null) 0 else w.queued_frames.load(.monotonic);
        return result;
    }

    pub fn position(p: *const Playback) f64 {
        const frame = if (p.queue) |q| q.position.load(.acquire) else p.last.content_frame;
        return @as(f64, @floatFromInt(frame)) / rate;
    }

    fn count(value: ?u64) j.V {
        return if (value) |v| j.int(@intCast(v)) else .null;
    }

    // A successful attach only grants access to the queue. The stream
    // advances when its own content is consumed, even if it is silent.
    // Use a single sample of the meter for both phase and frame counts.
    pub fn phase(p: *const Playback, r: Stats) Phase {
        if (r.completed_ns != null) return .completed;
        const w = p.worker orelse return if (p.failure != null) .failed else .stopped;
        if (w.failed.load(.acquire)) return .failed;
        return if (r.output_frames > r.missing_frames) .playing else .preparing;
    }

    pub fn status(p: *const Playback, a: j.A) !j.V {
        const r = p.stats();
        const t = j.V{ .float = @as(f64, @floatFromInt(r.content_frame)) / rate };
        const revision = if (p.worker) |w| w.rendering_revision.load(.acquire) else p.stopped_revision;
        const state = p.phase(r);
        var value = try j.obj(a, .{
            .phase = j.string(@tagName(state)),
            .waitingFor = if (state == .preparing) j.string(@tagName(r.waitingFor())) else j.V.null,
            .lengthFrames = count(r.length_frames),
            .consumedFrames = count(r.consumed_frames),
            .completedNs = count(r.completed_ns),
            .playing = j.V{ .bool = state == .preparing or state == .playing },
            .preparing = j.V{ .bool = state == .preparing },
            .silent = j.V{ .bool = p.silent },
            .player = j.string(try a.dupe(u8, p.player)),
            .revision = j.int(revision),
            .t = t,
            .position = t,
            .rate = j.int(rate),
            .startedNs = count(p.started_ns),
            .outputFrames = count(r.output_frames),
            .callbacks = count(r.callbacks),
            .underruns = count(r.underruns),
            .missingFrames = count(r.missing_frames),
            .maxGapFrames = count(r.max_gap_frames),
            .maxCallbackNs = count(r.max_callback_ns),
            .maxPumpNs = count(r.max_pump_ns),
            .maxRenderNs = count(r.max_render_ns),
            .producerNs = count(r.producer_ns),
            .firstRenderNs = count(r.first_render_ns),
            .firstBlockNs = count(r.first_block_ns),
            .deviceGeneration = count(r.device_generation),
            .deviceReused = j.V{ .bool = r.device_reused },
            .deviceAttachedNs = count(r.device_attached_ns),
            .stoppedNs = count(r.stopped_ns),
            .firstCallbackNs = count(r.first_callback_ns),
            .firstSignalNs = count(r.first_signal_ns),
            .firstUpdateNs = count(r.first_update_ns),
            .firstUpdateFrame = count(r.first_update_frame),
            .firstBlendFrames = count(r.first_blend_frames),
            .peak = j.V{ .float = r.peak },
            .checksum = j.string(try a.print("{d}", .{r.checksum})),
            .blocks = count(r.blocks),
            .switches = count(r.switches),
            .skippedUpdates = count(r.skipped_updates),
            .queuedFrames = count(r.queued_frames),
        });
        if (state == .failed) {
            const err = if (p.worker) |w| w.failure.? else p.failure.?;
            const diagnostic = if (p.worker) |w| w.diagnostic else p.diagnostic;
            try value.object.put(a, "error", j.string(@errorName(err)));
            try value.object.put(a, "message", j.string(try a.dupe(u8, diagnostic)));
        }
        return value;
    }

    fn active(p: *Playback) !*Worker {
        const w = p.worker orelse return error.PlaybackStopped;
        if (w.failed.load(.acquire)) return w.failure.?;
        return w;
    }

    pub fn check(p: *Playback) !void {
        // A one-frame range may have finished before the waiting command
        // reacquires its session gate.
        if (p.completed()) return;
        _ = try p.active();
    }

    pub fn seek(p: *Playback, seconds: f64) !void {
        if (p.length_frames != null) return error.FixedPlaybackRange;
        const target = try frameAt(seconds);
        const w = try p.active();
        p.anchor = target;
        w.send(.{ .seek = target });
    }

    pub fn update(p: *Playback, session: anytype) !void {
        return p.updateWithMonitor(session, null);
    }

    pub fn updateWithMonitor(p: *Playback, session: anytype, monitor: ?Monitor) !void {
        _ = try p.active();
        if (p.draft) return;
        const owner = session.spaces.get(p.space) orelse return error.MissingSpace;
        const revision = (try j.field(owner.store.current(), "revision")).integer;
        var next: ?*MonitorSnapshot = null;
        errdefer if (next) |m| m.release();
        if (p.monitor) |previous| {
            const resolved = monitor orelse return error.MonitorUnavailable;
            if (!j.eq(previous.value.editor, resolved.editor)) return error.MonitorUnavailable;
            if (!merge.equal(previous.value.view, resolved.view)) next = try MonitorSnapshot.create(resolved);
        } else if (monitor != null) return error.MonitorUnavailable;
        if (p.revision == revision and next == null) return;
        try p.publish(session, owner.store.head, p.anchor, p.player, next);
    }

    pub fn start(p: *Playback, session: anytype, report: ?j.A, space: j.S, id: i64, revision: i64, seconds: f64, player: ?j.S) !void {
        return p.startWithMonitor(session, report, space, id, revision, seconds, player, null);
    }

    pub fn startWithMonitor(p: *Playback, session: anytype, report: ?j.A, space: j.S, id: i64, revision: i64, seconds: f64, player: ?j.S, monitor: ?Monitor) !void {
        if (monitor != null and player != null) return error.AmbiguousPresentation;
        const anchor = try frameAt(seconds);
        const owner = session.spaces.get(space) orelse return error.MissingSpace;
        if ((try j.field(owner.store.current(), "revision")).integer != revision) return error.StaleRevision;
        const name = if (monitor != null) "" else try players.select(report, &owner.modules, owner.store.current(), id, player);
        try p.begin(session, space, id, owner.store.head, anchor, name, false, monitor);
    }

    pub fn pump(p: *Playback, session: anytype, space: j.S, id: i64, revision: i64, seconds: f64) !void {
        return p.pumpPlayer(session, space, id, revision, seconds, null);
    }

    /// Commands supply state changes only. No calls are required for progress.
    pub fn pumpPlayer(p: *Playback, session: anytype, space: j.S, id: i64, revision: i64, seconds: f64, player: ?j.S) !void {
        if (!p.bound(session, space, id, false)) return p.start(session, null, space, id, revision, seconds, player);
        const owner = session.spaces.get(space) orelse return error.MissingSpace;
        if ((try j.field(owner.store.current(), "revision")).integer != revision) return error.StaleRevision;
        const name = try players.select(null, &owner.modules, owner.store.current(), id, player);
        try p.publish(session, owner.store.head, try frameAt(seconds), name, null);
    }

    /// A job preview owns a complete isolated graph, including staged assets.
    /// Start a new run for a new job, even at the same environment revision.
    pub fn pumpDraft(p: *Playback, session: anytype, space: j.S, id: i64, draft: j.V, seconds: f64, player: ?j.S) !void {
        const anchor = try frameAt(seconds);
        const owner = session.spaces.get(space) orelse return error.MissingSpace;
        const same = p.bound(session, space, id, true);
        const revision = (try j.field(draft, "revision")).integer;
        const snapshot = if (same and revision == p.revision) p.snapshot.?.retain() else try Snapshot.fromValue(heap, draft, owner.store.head);
        defer snapshot.release();
        const name = try players.select(null, &owner.modules, snapshot.value, id, player);
        if (!same) return p.begin(session, space, id, snapshot, anchor, name, true, null);
        try p.publish(session, snapshot, anchor, name, null);
    }

    fn bound(p: *Playback, session: anytype, space: j.S, id: i64, draft: bool) bool {
        return p.worker != null and p.monitor == null and p.owner == @as(*anyopaque, @ptrCast(session)) and p.draft == draft and p.id == id and j.eq(p.space, space);
    }

    fn publish(p: *Playback, session: anytype, snapshot: *Snapshot, anchor: i64, name: j.S, next: ?*MonitorSnapshot) !void {
        const w = try p.active();
        const started = now(w.q.io);
        const seeked = anchor != p.anchor;
        const player_changed = !j.eq(name, p.player);
        const changed = p.snapshot.? != snapshot;
        if (!changed and !player_changed and !seeked and next == null) return;
        const packages_changed = changed and !merge.equal(try j.field(p.snapshot.?.value, "packages"), try j.field(snapshot.value, "packages"));
        const copy = if (player_changed) try heap.dupe(u8, name) else p.player;
        errdefer if (player_changed) heap.free(copy);
        const registry = if (packages_changed or player_changed)
            try Registry.createWithMonitor(session.modulesOf(p.space), snapshot.value, name, if (p.monitor) |m| m.value else null)
        else
            null;
        if (player_changed) heap.free(p.player);
        p.player = copy;
        p.anchor = anchor;
        p.revision = snapshot.value.object.get("revision").?.integer;
        if (changed) {
            const previous = p.snapshot.?;
            p.snapshot = snapshot.retain();
            previous.release();
        }
        if (next) |m| {
            p.monitor.?.release();
            p.monitor = m;
        }
        w.send(.{
            .snapshot = if (changed) snapshot.retain() else null,
            .monitor = if (next) |m| m.retain() else null,
            .registry = registry,
            .seek = if (seeked) anchor else null,
        });
        p.max_pump_ns = @max(p.max_pump_ns, now(w.q.io) - started);
    }

    fn begin(p: *Playback, session: anytype, space: j.S, id: i64, snapshot: *Snapshot, anchor: i64, player: j.S, draft: bool, monitor: ?Monitor) !void {
        const end_frame = if (p.length_frames) |length| anchor + try lengthFrames(length) else null;
        const driver = p.output orelse return error.AudioOutputUnavailable;
        if ((driver.open == null) != (driver.close == null)) return error.InvalidAudioOutput;
        const started = now(session.io);
        const service = if (driver.open == null) try session.playback_hub.outputDevice(session.io) else null;
        const w = try heap.create(Worker);
        {
            errdefer heap.destroy(w);
            const key = try heap.dupe(u8, space);
            errdefer heap.free(key);
            const name = try heap.dupe(u8, player);
            errdefer heap.free(name);
            const initial = if (monitor) |m| try MonitorSnapshot.create(m) else null;
            errdefer if (initial) |m| m.release();
            const registry = try Registry.createWithMonitor(session.modulesOf(space), snapshot.value, player, monitor);
            p.deinit();
            p.space = key;
            p.player = name;
            p.monitor = initial;
            w.* = .{
                .driver = driver,
                .service = service,
                .q = .{
                    .io = session.io,
                    .started_ns = started,
                    .end_frame = end_frame,
                    .silent = p.silent,
                    .meter = p.meter,
                    .position = .init(anchor),
                    // Read the initial position and callback count from the
                    // same publication even when the first pull races status.
                    .live = .{ .content_frame = .init(anchor) },
                },
                .id = id,
                .snapshot = snapshot.retain(),
                .monitor = if (initial) |m| m.retain() else null,
                .registry = registry,
                .scheduled = anchor,
                .seek_frame = anchor,
            };
        }
        p.worker = w;
        p.queue = &w.q;
        p.owner = session;
        p.draft = draft;
        p.id = id;
        p.snapshot = snapshot.retain();
        p.revision = snapshot.value.object.get("revision").?.integer;
        p.anchor = anchor;
        p.started_ns = started;
        errdefer p.stop();
        // A nonblocking start on an isolated connection must also allow
        // immediate stop while a slow renderer is still in native code.
        // Standalone drivers may borrow stack memory and still require join.
        if (session.gate != null or service != null) {
            const producers = &session.playback_hub.producers;
            try producers.reserve(session.io);
            w.producers = producers;
            const thread = std.Thread.spawn(.{ .stack_size = 16 * 1024 * 1024 }, Worker.run, .{w.retain()}) catch |err| {
                w.release();
                return err;
            };
            thread.detach();
        } else {
            w.thread = try std.Thread.spawn(.{ .stack_size = 16 * 1024 * 1024 }, Worker.run, .{w});
        }
        // Both modes run the same worker. A synchronous caller can receive
        // startup errors immediately. GUI observers need not wait for LLVM.
        if (!p.async_start) {
            w.ready.waitUncancelable(session.io);
            try p.check();
        }
        p.max_pump_ns = now(session.io) - started;
    }
};
