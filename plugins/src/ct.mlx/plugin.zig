//! One allocation domain per installed MLX image. Only the library owns
//! cache policy. Model packages account for the arrays they keep alive.
const ct = @import("cutrans");
const native = @import("platform/loader.zig");
const provider = "ct.mlx";
const mlx = @import("mlx");

comptime {
    mlx.Borrow.implement(&borrow);
    mlx.Release.implement(&release);
}

const Api = struct {
    retain: *const fn () callconv(.c) c_int,
    release: *const fn () callconv(.c) void,
    shrink: *const fn () callconv(.c) void,
    memory: *const fn (*usize, *usize) callconv(.c) c_int,
    report: *const fn (*anyopaque, *const fn (*anyopaque, usize, usize) callconv(.c) void) callconv(.c) void,
    dot: *const fn ([*]const f32, [*]const f32, usize, *f32) callconv(.c) c_int,
};
const Input = struct { path: ct.String };
const Library = struct {
    image: *anyopaque,
    api: Api,
    cost: ct.Memory.Ticket,

    pub fn init(memory: *ct.Memory, input: Input) !Library {
        // Neither the device context nor its transient allocations have a
        // per-allocation callback. A live sample is exposed below, separately
        // from the distinct model buffers already charged to their owners.
        const cost = memory.account(0, .unknown) orelse return error.OutOfMemory;
        errdefer cost.release();
        const image = native.open(input.path) orelse return error.LibraryMissing;
        errdefer _ = native.dlclose(image);
        var api: Api = undefined;
        inline for (@typeInfo(Api).@"struct".field_names) |field| {
            @field(api, field) = @ptrCast(@alignCast(native.dlsym(image, "ct_mlx_native_" ++ field) orelse return error.LibraryIncomplete));
        }
        if (api.retain() != 1) return error.DeviceUnavailable;
        api.report(memory, snapshot);
        return .{ .image = image, .api = api, .cost = cost };
    }
    fn snapshot(context: *anyopaque, active: usize, idle: usize) callconv(.c) void {
        const memory: *ct.Memory = @ptrCast(@alignCast(context));
        // MLX can purge the whole free list while retaining live arrays.
        memory.reportPool(memory, active, idle, idle, 5000);
    }
    pub fn shrink(self: *Library, memory: *ct.Memory) void {
        self.api.shrink();
        self.api.report(memory, snapshot);
    }
    pub fn deinit(self: *Library, _: *ct.Memory) void {
        self.api.release();
        _ = native.dlclose(self.image);
        self.cost.release();
    }
};
const Pool = ct.Pool(Library, Input);
const Ticket = union(enum) {
    pooled: Pool,
    direct: Library,

    fn api(self: *const Ticket) Api {
        return switch (self.*) {
            .pooled => |p| p.item.api,
            .direct => |d| d.api,
        };
    }
};

fn borrow(raw: *ct.CT) callconv(.c) ?*anyopaque {
    const call = ct.Call{ .raw = raw };
    const input = Input{ .path = call.file(provider, "libcutrans-mlx.dylib") orelse return null };
    if (call.cancelled()) return null;
    const ticket = call.allocator().create(Ticket) catch return null;
    var status: ct.InstanceStatus = .unavailable;
    if (Pool.borrow(call, .{ .kind = "allocator/1", .key = "", .status = &status }, input)) |pool| {
        ticket.* = .{ .pooled = pool };
    } else {
        if (status != .budget or call.cancelled()) {
            call.allocator().destroy(ticket);
            return null;
        }
        ticket.* = .{ .direct = Library.init(call.memory(), input) catch {
            call.allocator().destroy(ticket);
            return null;
        } };
    }
    if (call.cancelled()) {
        release(raw, ticket);
        return null;
    }
    return ticket;
}

fn release(raw: *ct.CT, handle: *anyopaque) callconv(.c) void {
    const ticket: *Ticket = @ptrCast(@alignCast(handle));
    const call = ct.Call{ .raw = raw };
    switch (ticket.*) {
        .pooled => |pool| {
            pool.item.api.report(pool.item.cost.memory, Library.snapshot);
            pool.release();
        },
        .direct => |*library| library.deinit(call.memory()),
    }
    call.allocator().destroy(ticket);
}

export fn ct_mlx_memory(ticket: *const Ticket, active: *usize, cache: *usize) c_int {
    return ticket.api().memory(active, cache);
}

export fn ct_mlx_dot_f32(ticket: *const Ticket, a: [*]const f32, b: [*]const f32, n: usize, result: *f32) c_int {
    return ticket.api().dot(a, b, n, result);
}
