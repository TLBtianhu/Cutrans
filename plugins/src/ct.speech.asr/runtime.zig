//! The caller has already selected the model. Look up its package on every
//! call, then lease only the network or dictionary needed at this stage.
const std = @import("std");
const ct = @import("cutrans");
const session = @import("session");
const mlx = @import("mlx");
const Native = session.Native;
const Borrow = session.Borrow;
const provider = "ct.speech.asr";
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

    pub const Input = struct { image: ct.String, path: ct.String, aligner: bool };
    pub const prefix = "ct_qwen_";
    pub const version = 2;

    pub fn load(self: Api, _: *ct.Memory, input: Input) !session.Model {
        var bytes: usize = 0;
        const raw = self.open(input.path, input.aligner, &bytes) orelse return error.ModelNotReady;
        return .{ .raw = raw, .bytes = bytes };
    }
};

/// Tokenization and detection only share immutable tables. The per-utterance
/// history and text outputs are initialized afresh for each call.
pub fn Table(comptime T: type, comptime kind: ct.String) type {
    return struct {
        const Self = @This();
        pub const Input = []const u8;
        data: T,

        pub fn init(memory: *ct.Memory, dir: Input) !Self {
            return .{ .data = try T.init(memory.allocator(), dir) };
        }
        pub fn deinit(self: *Self) void {
            self.data.deinit();
        }
        pub fn open(raw: *ct.CT, dir: Input) !Borrow(Self) {
            const ctx = ct.Call{ .raw = raw };
            return Borrow(Self).acquire(ctx, .{
                .kind = kind,
                .key = try modelDigest(ctx),
            }, dir);
        }
        pub const Handle = Borrow(Self);
    };
}

pub const SpeechHandle = struct {
    release: mlx.Release.Linked,
    pool: *anyopaque,
    session: Borrow(Native(Api)),

    pub fn close(self: SpeechHandle) void {
        self.session.close();
        self.release.invoke(.{self.pool});
    }
};
pub fn speech(call: *ct.CT, file: ct.String, aligner: bool) !SpeechHandle {
    const ctx = ct.Call{ .raw = call };
    // Silent inputs must not start a device. Each actual model user holds
    // its own pool lease through load, execution and private teardown.
    const borrow = mlx.Borrow.linked(ctx) orelse return error.MissingMLX;
    const release = mlx.Release.linked(ctx) orelse return error.MissingMLX;
    const pool = borrow.invoke(.{}) orelse {
        if (ctx.cancelled()) return error.Cancelled;
        return error.MissingMLX;
    };
    errdefer release.invoke(.{pool});
    const model = try Borrow(Native(Api)).acquire(ctx, .{
        .kind = if (aligner) "qwen3-forced-aligner/2" else "qwen3-asr/2",
        .key = try modelDigest(ctx),
    }, .{
        .image = ctx.file(provider, "libcutrans-speech.dylib") orelse return error.SpeechRuntimeMissing,
        .path = file,
        .aligner = aligner,
    });
    return .{ .release = release, .pool = pool, .session = model };
}
