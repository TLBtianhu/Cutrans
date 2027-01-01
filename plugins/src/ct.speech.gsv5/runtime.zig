//! Each model, quality mode and optional adapter has its own exclusive session.
const std = @import("std");
const ct = @import("cutrans");
const session = @import("session");
const Native = session.Native;
const Borrow = session.Borrow;

pub const provider = "ct.speech.gsv5";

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

    pub const Input = struct { image: ct.String, path: ct.String, tune: ?ct.String };
    pub const prefix = "ct_voice_";
    pub const version = 4;

    pub fn load(self: Voice, memory: *ct.Memory, input: Input) !session.Model {
        var exhausted = false;
        const raw = self.open(input.path, input.tune, memory, &exhausted) orelse {
            if (exhausted) return error.OutOfMemory;
            return if (input.tune != null) error.InvalidVoiceAdapter else error.ModelNotReady;
        };
        return .{ .raw = raw };
    }
};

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
    if (model[0] == 0) return error.ModelNotReady;
    const dir = ctx.file(model, "") orelse return error.ModelNotReady;
    const digest = ctx.fileDigest(model, "") orelse return error.ModelNotReady;
    var hash = std.crypto.hash.sha2.Sha256.init(.{});
    component(&hash, std.mem.span(digest));
    component(&hash, std.mem.span(model));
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
        .image = ctx.file(provider, "libcutrans-voice.dylib") orelse return error.SpeechRuntimeMissing,
        .path = dir,
        .tune = tune,
    };
    const handle = try Handle.acquire(ctx, .{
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
