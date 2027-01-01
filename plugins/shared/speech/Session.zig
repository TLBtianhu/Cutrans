//! Shared lifetime, accounting and progress for native speech sessions.
const std = @import("std");
const ct = @import("cutrans");
const c = std.c;

pub const Model = struct {
    raw: *anyopaque,
    // Explicitly reported bytes are charged separately from allocations
    // already made by the native engine through the instance memory table.
    bytes: ?usize = null,
};

/// Constructors consume paths synchronously. Only a native session and the
/// image exporting its methods survive. No CT or per-job allocator is retained.
pub fn Native(comptime Interface: type) type {
    return struct {
        const Self = @This();

        pub const Input = Interface.Input;

        image: *anyopaque,
        api: Interface,
        raw: *anyopaque,

        // The native runtime may also use libraries without a per-session
        // allocation API (ONNX, OpenJTalk, MLX bookkeeping and workspaces).
        opaque_cost: ct.Memory.Ticket,
        buffers: ?ct.Memory.Ticket,

        pub fn init(memory: *ct.Memory, input: Input) !Self {
            const opaque_cost = memory.account(0, .unknown) orelse return error.OutOfMemory;
            errdefer opaque_cost.release();
            const image = c.dlopen(input.image, .{ .NOW = true, .LOCAL = true }) orelse return error.SpeechRuntimeLoad;
            errdefer _ = c.dlclose(image);
            var api: Interface = undefined;
            inline for (@typeInfo(Interface).@"struct".field_names) |field| {
                @field(api, field) = @ptrCast(@alignCast(c.dlsym(image, Interface.prefix ++ field) orelse return error.SpeechRuntimeLoad));
            }
            if (api.abi() != Interface.version) return error.SpeechRuntimeLoad;
            const model = try api.load(memory, input);
            errdefer api.close(model.raw);
            const buffers = if (model.bytes) |bytes| memory.account(bytes, .known) orelse return error.OutOfMemory else null;
            return .{ .image = image, .api = api, .raw = model.raw, .opaque_cost = opaque_cost, .buffers = buffers };
        }
        pub fn deinit(self: *Self) void {
            self.api.close(self.raw);
            _ = c.dlclose(self.image);
            if (self.buffers) |ticket| ticket.release();
            self.opaque_cost.release();
        }
    };
}

/// On a budget miss use the same constructor privately. A rejected model or
/// malformed adapter reports its original error without opening it twice.
pub fn Borrow(comptime T: type) type {
    return struct {
        const Self = @This();
        const Build = struct { input: T.Input, failure: ?anyerror = null };
        value: *const T,
        owner: union(enum) { lease: ct.Lease, private: *ct.Memory },

        fn create(arg: ?*anyopaque, memory: *ct.Memory) callconv(.c) ?*anyopaque {
            const heap = memory.allocator();
            const build: *Build = @ptrCast(@alignCast(arg.?));
            const item = heap.create(T) catch {
                build.failure = error.OutOfMemory;
                return null;
            };
            item.* = T.init(memory, build.input) catch |err| {
                heap.destroy(item);
                build.failure = err;
                return null;
            };
            return item;
        }
        fn destroy(ptr: ?*anyopaque, memory: *ct.Memory) callconv(.c) void {
            const heap = memory.allocator();
            const item: *T = @ptrCast(@alignCast(ptr.?));
            item.deinit();
            heap.destroy(item);
        }
        pub fn acquire(ctx: ct.Call, spec: ct.Instance, input: T.Input) !Self {
            var build = Build{ .input = input };
            var status: ct.InstanceStatus = .unavailable;
            var options = spec;
            options.status = &status;
            if (ctx.acquire(options, &build, create, destroy)) |lease| {
                return .{ .value = @ptrCast(@alignCast(lease.object)), .owner = .{ .lease = lease } };
            }
            // Only retention budget misses justify reopening a large model.
            if (ctx.cancelled() or status == .cancelled) return error.Cancelled;
            if (build.failure) |err| if (err != error.OutOfMemory or status != .budget) return err;
            return switch (status) {
                .budget => private(ctx, input),
                .invalid => error.InvalidInstance,
                else => error.InstanceUnavailable,
            };
        }
        pub fn private(ctx: ct.Call, input: T.Input) !Self {
            if (ctx.cancelled()) return error.Cancelled;
            var build = Build{ .input = input };
            const memory = ctx.memory();
            const ptr = create(&build, memory) orelse return build.failure.?;
            if (ctx.cancelled()) {
                destroy(ptr, memory);
                return error.Cancelled;
            }
            return .{ .value = @ptrCast(@alignCast(ptr)), .owner = .{ .private = memory } };
        }
        pub fn close(self: Self) void {
            switch (self.owner) {
                .lease => |lease| lease.release(),
                .private => |memory| destroy(@constCast(self.value), memory),
            }
        }
    };
}

pub fn notify(raw: ?*anyopaque, x: f64, message: [*:0]const u8) callconv(.c) c_int {
    const span: *Span = @ptrCast(@alignCast(raw));
    // A text-frontend poll need not publish a progress event.
    if (message[0] == 0) return @intFromBool(!(ct.Call{ .raw = span.c }).cancelled());
    // Every stage of the engine counts from zero. The job only moves forward.
    span.seen = @max(span.seen, span.from + (span.to - span.from) * std.math.clamp(x, 0, 1));
    return span.c.progress.?(span.c, @min(span.seen, 1), message);
}
pub const Span = struct { c: *ct.CT, from: f64, to: f64, seen: f64 = 0 };

test "only a budget rejection can reopen a model privately" {
    const Probe = struct {
        const Input = *[2]u32;
        var status: ct.InstanceStatus = .budget;
        counts: Input,
        fn init(_: *ct.Memory, counts: Input) !@This() {
            counts[0] += 1;
            return .{ .counts = counts };
        }
        fn deinit(self: *@This()) void {
            self.counts[1] += 1;
        }
        fn reject(_: [*c]ct.CT, _: [*c]const u8, _: [*c]const u8, _: ?*const anyopaque, _: usize, _: u32, _: usize, _: ?*anyopaque, _: ct.abi.CTCreateInstance, _: ct.abi.CTDropInstance, _: ct.abi.CTShrinkInstance, _: [*c]?*anyopaque, result: [*c]u32) callconv(.c) ?*anyopaque {
            result.* = @backingInt(status);
            return null;
        }
        fn stop(_: [*c]ct.CT) callconv(.c) c_int {
            return 1;
        }
        fn keep(_: [*c]ct.CT) callconv(.c) c_int {
            return 0;
        }
    };
    const Storage = struct {
        var space: [128]u8 align(16) = undefined;
        fn allocate(_: ?*anyopaque, size: usize, alignment: usize) callconv(.c) ?*anyopaque {
            std.debug.assert(size <= space.len and alignment <= 16);
            return &space;
        }
        fn free(_: ?*anyopaque, ptr: ?*anyopaque) callconv(.c) void {
            std.debug.assert(ptr == @as(*anyopaque, &space));
        }
    };
    var memory: ct.Memory = undefined;
    memory.context = null;
    memory.alloc = Storage.allocate;
    memory.free = Storage.free;
    var raw = ct.CT{ .memory = @ptrCast(&memory), .acquireInstance = Probe.reject, .cancelled = Probe.stop };
    const ctx = ct.Call{ .raw = &raw };
    const spec = ct.Instance{ .kind = "test", .key = "" };
    var counts = [2]u32{ 0, 0 };
    try std.testing.expectError(error.Cancelled, Borrow(Probe).acquire(ctx, spec, &counts));
    try std.testing.expectEqual([2]u32{ 0, 0 }, counts);
    raw.cancelled = Probe.keep;
    Probe.status = .invalid;
    try std.testing.expectError(error.InvalidInstance, Borrow(Probe).acquire(ctx, spec, &counts));
    Probe.status = .unavailable;
    try std.testing.expectError(error.InstanceUnavailable, Borrow(Probe).acquire(ctx, spec, &counts));
    Probe.status = .failed;
    try std.testing.expectError(error.InstanceUnavailable, Borrow(Probe).acquire(ctx, spec, &counts));
    Probe.status = .cancelled;
    try std.testing.expectError(error.Cancelled, Borrow(Probe).acquire(ctx, spec, &counts));
    try std.testing.expectEqual([2]u32{ 0, 0 }, counts);
    Probe.status = .budget;
    const private = try Borrow(Probe).acquire(ctx, spec, &counts);
    private.close();
    try std.testing.expectEqual([2]u32{ 1, 1 }, counts);
}

test "a child stage stays in the current line's interval and respects cancellation" {
    const Job = struct {
        var value: f64 = 0;
        fn progress(_: [*c]ct.CT, fraction: f64, _: [*c]const u8) callconv(.c) c_int {
            value = fraction;
            return 1;
        }
        fn stop(_: [*c]ct.CT) callconv(.c) c_int {
            return 1;
        }
    };
    var raw = ct.CT{ .progress = Job.progress, .cancelled = Job.stop };
    var span = Span{ .c = &raw, .from = 0.25, .to = 0.5 };
    try std.testing.expectEqual(1, notify(&span, 0.5, "识别"));
    try std.testing.expectEqual(0.375, Job.value);
    try std.testing.expectEqual(1, notify(&span, 0, "对齐"));
    try std.testing.expectEqual(0.375, Job.value);
    try std.testing.expectEqual(1, notify(&span, 1.5, "完成"));
    try std.testing.expectEqual(0.5, Job.value);
    try std.testing.expectEqual(0, notify(&span, 0, ""));
    try std.testing.expectEqual(0.5, Job.value);
}
