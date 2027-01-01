const ct = @import("cutrans");
const std = @import("std");
extern fn usleep(microseconds: u32) c_int;

const Curve = [65536]f64;
const idle_ms = 1500;

fn decode(code: u16) f64 {
    const v = @as(f64, @floatFromInt(code)) / 65535;
    return if (v <= 0.04045) v / 12.92 else std.math.pow(f64, (v + 0.055) / 1.055, 2.4);
}

const Table = struct {
    memory: *ct.Memory,
    curve: ?*Curve = null,
    readers: usize = 0,
    busy: u8 = 0,

    fn populate(self: *Table) !void {
        const curve = try self.memory.allocator().create(Curve);
        for (curve, 0..) |*v, i| v.* = decode(@intCast(i));
        self.curve = curve;
    }

    pub fn init(memory: *ct.Memory, broken: bool) !Table {
        var table = Table{ .memory = memory };
        try table.populate();
        errdefer table.deinit(memory);
        if (broken) return error.InvalidCalibration;
        table.report();
        return table;
    }

    fn lock(self: *Table) void {
        while (@cmpxchgWeak(u8, &self.busy, 0, 1, .acquire, .monotonic) != null) _ = usleep(100);
    }
    fn unlock(self: *Table) void {
        @atomicStore(u8, &self.busy, 0, .release);
    }
    fn report(self: *Table) void {
        const size: u64 = if (self.curve != null) @sizeOf(Curve) else 0;
        const idle: u64 = if (self.readers == 0) size else 0;
        self.memory.reportPool(self.memory, size - idle, idle, idle, idle_ms);
    }
    // Only the first reader after shrink rebuilds. Actual reads never hold the lock.
    fn enter(self: *Table) !*const Curve {
        self.lock();
        defer self.unlock();
        if (self.curve == null) try self.populate();
        self.readers += 1;
        self.report();
        return self.curve.?;
    }
    fn leave(self: *Table) void {
        self.lock();
        defer self.unlock();
        self.readers -= 1;
        self.report();
    }
    pub fn shrink(self: *Table, memory: *ct.Memory) void {
        self.deinit(memory);
        self.report();
    }
    pub fn deinit(self: *Table, memory: *ct.Memory) void {
        if (self.curve) |curve| memory.allocator().destroy(curve);
        self.curve = null;
    }
};

// A scheduling probe only. No timing or pool diagnostics enter the projection.
fn pause(c: ct.Call, ms: u32) bool {
    for (0..ms) |_| {
        if (c.cancelled()) return false;
        _ = usleep(1000);
    }
    return !c.cancelled();
}

export fn lease_decode(raw: *ct.CT, a: u16, b: u16, ms: u32, broken: u32, out: *[2]f64) ct.InstanceStatus {
    const c = ct.Call{ .raw = raw };
    var status: ct.InstanceStatus = undefined;
    const table = ct.Pool(Table, bool).borrow(c, .{
        .kind = "srgb16/1",
        .key = if (broken != 0) "bad" else "standard",
        .status = &status,
    }, broken != 0) orelse {
        if (c.cancelled() or status == .cancelled) return .cancelled;
        if (status != .budget) return status;
        if (broken != 0) return .failed;
        out.* = .{ decode(a), decode(b) };
        return .ok;
    };
    defer table.release();
    const curve = table.item.enter() catch return .failed;
    defer table.item.leave();
    out[0] = curve[a];
    if (!pause(c, ms)) return .cancelled;
    out[1] = curve[b];
    return .ok;
}
