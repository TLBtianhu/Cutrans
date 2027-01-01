//! Build alongside an unchanged copy of the speech adapter. Python invokes
//! these entry points on separate threads with real ONNX models and vDSP.
const std = @import("std");
const Session = @import("voice").Session;
const audio = @import("voice").audio;
const heap = std.heap.c_allocator;

export fn openModel(path: [*:0]const u8) ?*Session {
    const s = heap.create(Session) catch return null;
    s.* = Session.load(std.mem.span(path)) catch {
        heap.destroy(s);
        return null;
    };
    return s;
}

export fn modelEnv(s: *Session) usize {
    return @intFromPtr(s.runtime.env);
}

export fn inputs(s: *Session) usize {
    var count: usize = 0;
    s.check(s.runtime.api.SessionGetInputCount.?(s.session, &count)) catch return 0;
    return count;
}

export fn closeModel(s: *Session) void {
    s.deinit();
    heap.destroy(s);
}

const Execute = *const fn (*anyopaque, [*]const f32, [*]const f32, [*]f32, [*]f32) callconv(.c) void;
var execute: Execute = undefined;
var observed: usize = 0;
var address_bits: usize = 0;

// The real function is supplied by the test runner. Observe all four buffers
// at the exact call boundary, then pass all five arguments through.
export fn vDSP_DFT_Execute(plan: *anyopaque, x: [*]const f32, y: [*]const f32, re: [*]f32, im: [*]f32) void {
    observed += 1;
    address_bits |= @intFromPtr(x) | @intFromPtr(y) | @intFromPtr(re) | @intFromPtr(im);
    execute(plan, x, y, re, im);
}

export fn features(fn_ptr: Execute, pcm: [*]const f32, n: usize, digest: *[32]u8) usize {
    execute = fn_ptr;
    observed = 0;
    address_bits = 0;
    const result = audio.features(heap, heap, pcm[0..n]) catch return 0;
    defer heap.free(result.spec);
    defer heap.free(result.mel);
    var hash = std.crypto.hash.sha2.Sha256.init(.{});
    hash.update(std.mem.sliceAsBytes(result.spec));
    hash.update(std.mem.sliceAsBytes(result.mel));
    digest.* = hash.finalResult();
    if (address_bits % 64 != 0) return 0;
    return observed;
}
