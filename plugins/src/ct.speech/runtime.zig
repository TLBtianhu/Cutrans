//! The caller has already selected the model. Look up its package on every
//! call, then lease only the network or dictionary needed at this stage.
const std = @import("std");
const ct = @import("cutrans");
const c = std.c;
const provider = "ct.speech";
const package = "ct.speech.models";

pub fn models(call: *ct.CT, path: ct.String) ?[:0]const u8 {
    const ctx = ct.Call{ .raw = call };
    return std.mem.span(ctx.file(package, path) orelse return null);
}

/// The recognition models and their tables use fixed subpaths per kind.
fn modelDigest(ctx: ct.Call) ![]const u8 {
    return std.mem.span(ctx.fileDigest(package, "speech/Models") orelse return error.ModelNotReady);
}

const Api = struct {
    abi: *const fn () callconv(.c) u32,
    open: *const fn (ct.String, bool, *usize) callconv(.c) ?*anyopaque,
    close: *const fn (*anyopaque) callconv(.c) void,
    asr: *const fn (*anyopaque, [*]const f32, c_int, u32, [*]u32, c_int) callconv(.c) c_int,
    @"align": *const fn (*anyopaque, [*]const f32, c_int, [*]const u32, c_int, [*]u32, c_int) callconv(.c) c_int,
};
pub const Request = extern struct {
    voice: [*]const f32,
    frames: usize,
    said: ct.String,
    said_language: ct.String,
    text: ct.String,
    language: ct.String,
    speed: f64,
    seed: u32,
    fine: u32,
    notify: ?*const fn (?*anyopaque, f64, ct.String) callconv(.c) c_int,
    user: ?*anyopaque,
};
const Voice = struct {
    abi: *const fn () callconv(.c) u32,
    open: *const fn (ct.String, ?ct.String, *ct.Memory, *bool) callconv(.c) ?*anyopaque,
    close: *const fn (?*anyopaque) callconv(.c) void,
    shrink: *const fn (*anyopaque) callconv(.c) void,
    speak: *const fn (*anyopaque, *ct.Memory, *const Request, *?[*]f32, *usize) callconv(.c) c_int,
};

/// Constructors consume paths synchronously. Only a native session and the
/// image exporting its methods survive. No CT or per-job allocator is retained.
fn Native(comptime Interface: type) type {
    return struct {
        const Self = @This();
        const voice = Interface == Voice;
        const prefix = if (voice) "ct_voice_" else "ct_qwen_";
        const library = if (voice) "libcutrans-voice.dylib" else "libcutrans-speech.dylib";
        pub const Input = struct {
            image: ct.String,
            path: ct.String,
            aligner: bool = false,
            tune: ?ct.String = null,
        };

        image: *anyopaque,
        api: Interface,
        raw: *anyopaque,

        // The native runtime may also use libraries without a per-session
        // allocation API (ONNX, OpenJTalk, MLX bookkeeping and workspaces).
        opaque_cost: ct.Memory.Ticket,
        buffers: ?ct.Memory.Ticket,

        fn init(memory: *ct.Memory, input: Input) !Self {
            const opaque_cost = memory.account(0, .unknown) orelse return error.OutOfMemory;
            errdefer opaque_cost.release();
            const image = c.dlopen(input.image, .{ .NOW = true, .LOCAL = true }) orelse return error.SpeechRuntimeLoad;
            errdefer _ = c.dlclose(image);
            var api: Interface = undefined;
            inline for (@typeInfo(Interface).@"struct".field_names) |field| {
                @field(api, field) = @ptrCast(@alignCast(c.dlsym(image, prefix ++ field) orelse return error.SpeechRuntimeLoad));
            }
            if (api.abi() != (if (voice) @as(u32, 4) else 2)) return error.SpeechRuntimeLoad;
            var bytes: usize = 0;
            var exhausted = false;
            const raw = if (voice)
                api.open(input.path, input.tune, memory, &exhausted) orelse {
                    if (exhausted) return error.OutOfMemory;
                    return if (input.tune != null) error.InvalidVoiceAdapter else error.ModelNotReady;
                }
            else
                api.open(input.path, input.aligner, &bytes) orelse return error.ModelNotReady;
            errdefer api.close(raw);
            // GSV routes each allocation and mapping to this memory directly.
            // MLX reports distinct backing buffers after materializing weights.
            const buffers = if (voice) null else memory.account(bytes, .known) orelse return error.OutOfMemory;
            return .{ .image = image, .api = api, .raw = raw, .opaque_cost = opaque_cost, .buffers = buffers };
        }
        fn deinit(self: *Self) void {
            self.api.close(self.raw);
            _ = c.dlclose(self.image);
            if (self.buffers) |ticket| ticket.release();
            self.opaque_cost.release();
        }
    };
}

/// On a budget miss use the same constructor privately. A rejected model or
/// malformed adapter reports its original error without opening it twice.
fn Borrow(comptime T: type) type {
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
        fn acquire(ctx: ct.Call, spec: ct.Instance, input: T.Input) !Self {
            var build = Build{ .input = input };
            if (ctx.acquire(spec, &build, create, destroy)) |lease| {
                return .{ .value = @ptrCast(@alignCast(lease.object)), .owner = .{ .lease = lease } };
            }
            // Cancelled waiters must not reopen a multi-gigabyte model privately.
            if (ctx.cancelled()) return error.Cancelled;
            if (build.failure) |err| if (err != error.OutOfMemory) return err;
            return private(ctx, input);
        }
        fn private(ctx: ct.Call, input: T.Input) !Self {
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

/// Tokenization and detection only share immutable tables. The per-utterance
/// history and text outputs are initialized afresh for each call.
pub fn Table(comptime T: type, comptime kind: ct.String) type {
    return struct {
        const Self = @This();
        const Input = []const u8;
        data: T,

        fn init(memory: *ct.Memory, dir: Input) !Self {
            return .{ .data = try T.init(memory.allocator(), dir) };
        }
        fn deinit(self: *Self) void {
            self.data.deinit();
        }
        pub fn open(raw: *ct.CT, dir: Input) !Borrow(Self) {
            const ctx = ct.Call{ .raw = raw };
            return Borrow(Self).acquire(ctx, .{
                .provider = provider,
                .kind = kind,
                .key = try modelDigest(ctx),
            }, dir);
        }
        pub const Handle = Borrow(Self);
    };
}

pub const SpeechHandle = Borrow(Native(Api));
pub fn speech(call: *ct.CT, file: ct.String, aligner: bool) !SpeechHandle {
    const ctx = ct.Call{ .raw = call };
    return SpeechHandle.acquire(ctx, .{
        .provider = provider,
        .kind = if (aligner) "qwen3-forced-aligner/2" else "qwen3-asr/2",
        .key = try modelDigest(ctx),
    }, .{
        .image = ctx.file(provider, Native(Api).library) orelse return error.SpeechRuntimeMissing,
        .path = file,
        .aligner = aligner,
    });
}

fn component(hash: *std.crypto.hash.sha2.Sha256, bytes: []const u8) void {
    hash.update(std.mem.asBytes(&bytes.len));
    hash.update(bytes);
}

fn shrinkVoice(ptr: ?*anyopaque, _: *ct.Memory) callconv(.c) void {
    const item: *Native(Voice) = @ptrCast(@alignCast(ptr.?));
    item.api.shrink(item.raw);
}

pub fn speak(call: *ct.CT, q: *const Request, model: ct.String, adapter: ct.String, out: *?[*]f32, count: *usize) !c_int {
    const ctx = ct.Call{ .raw = call };
    const base: ct.String = if (model[0] != 0) model else package;
    const path: ct.String = if (model[0] != 0) "" else "speech";
    const dir = ctx.file(base, path) orelse return error.ModelNotReady;
    const digest = ctx.fileDigest(base, path) orelse return error.ModelNotReady;
    var hash = std.crypto.hash.sha2.Sha256.init(.{});
    component(&hash, std.mem.span(digest));
    component(&hash, std.mem.span(base));
    component(&hash, std.mem.span(path));
    // The frontend lazily opens language-specific files under its own copy
    // of this directory. A relocated installation needs a fresh frontend.
    component(&hash, std.mem.span(dir));
    hash.update(std.mem.asBytes(&q.fine));
    var tune: ?ct.String = null;
    if (adapter[0] != 0) {
        tune = ctx.file(adapter, "") orelse return error.InvalidVoiceAdapter;
        const delta = ctx.fileDigest(adapter, "") orelse return error.InvalidVoiceAdapter;
        component(&hash, std.mem.span(delta));
        component(&hash, std.mem.span(adapter));
    }
    const key = hash.finalResult();
    const Handle = Borrow(Native(Voice));
    const input = Native(Voice).Input{
        .image = ctx.file(provider, Native(Voice).library) orelse return error.SpeechRuntimeMissing,
        .path = dir,
        .tune = tune,
    };
    const handle = try Handle.acquire(ctx, .{
        .provider = provider,
        .kind = "gsv5/4",
        .key = &key,
        .mode = .exclusive,
        .shrink = shrinkVoice,
    }, input);
    {
        defer handle.close();
        if (ctx.cancelled()) return error.Cancelled;
        const engine = handle.value;
        // The output is allocated directly by the call. It survives the
        // session even when an isolated native image closes immediately.
        const code = engine.api.speak(engine.raw, ctx.memory(), q, out, count);
        if (code != 7) return code;
        if (handle.owner == .private) return error.OutOfMemory;
        // Lazy loading can exceed the retained budget after a successful
        // open. End the lease before retrying once as private work.
    }
    const fallback = try Handle.private(ctx, input);
    defer fallback.close();
    const code = fallback.value.api.speak(fallback.value.raw, ctx.memory(), q, out, count);
    return if (code == 7) error.OutOfMemory else code;
}

test "a cancelled borrower never retries a rejected model privately" {
    const Probe = struct {
        const Input = *[2]u32;
        counts: Input,
        fn init(_: *ct.Memory, counts: Input) !@This() {
            counts[0] += 1;
            return .{ .counts = counts };
        }
        fn deinit(self: *@This()) void {
            self.counts[1] += 1;
        }
        fn reject(_: [*c]ct.CT, _: [*c]const u8, _: [*c]const u8, _: ?*const anyopaque, _: usize, _: u32, _: usize, _: ?*anyopaque, _: ct.abi.CTCreateInstance, _: ct.abi.CTDropInstance, _: ct.abi.CTShrinkInstance, _: [*c]?*anyopaque) callconv(.c) ?*anyopaque {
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
    const private = try Borrow(Probe).acquire(ctx, spec, &counts);
    private.close();
    try std.testing.expectEqual([2]u32{ 1, 1 }, counts);
}
