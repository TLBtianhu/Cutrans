//! Keep a long moving input window. All retained samples belong to the
//! resource, never to a previous call. A cache miss simply reads the window.
const std = @import("std");
const ct = @import("../Cutrans.zig");
const a = @import("root.zig");
const tag = "ct.audio.recall";

extern "c" fn malloc(usize) ?*anyopaque;
extern "c" fn free(?*anyopaque) void;

const History = struct {
    held: a.PCM,
    storage: []f32,

    fn release(raw: ?*anyopaque) callconv(.c) void {
        const r: *History = @ptrCast(@alignCast(raw));
        free(r.storage.ptr);
        free(r);
    }

    fn create(c: ct.Call, key: ct.String, samples: usize) ?*History {
        const cost = 2 * samples * @sizeOf(f32);
        const r: *History = @ptrCast(@alignCast(malloc(@sizeOf(History)) orelse return null));
        const data: [*]f32 = @ptrCast(@alignCast(malloc(cost) orelse {
            free(r);
            return null;
        }));
        r.* = .{ .held = .{}, .storage = data[0 .. 2 * samples] };
        const resource = c.resource(tag, r, @sizeOf(History) + cost, release, null) orelse {
            release(r);
            return null;
        };
        c.put(c.state(), key, resource);
        return r;
    }
};

pub fn takeAudio(c: ct.Call, id: u64, w: a.Window) ?a.PCM {
    const q = w.request(c) orelse return null;
    return a.read(c, c.read(id, q), w);
}

/// 'take' must return the same samples for every partition of a window.
/// A borrowed result is valid up to the next read using the same key.
pub fn recall(c: ct.Call, key: ct.String, w: a.Window, context: anytype, comptime take: fn (ct.Call, @TypeOf(context), a.Window) ?a.PCM) ?a.PCM {
    if (!w.valid()) return null;
    const state = c.get(c.state(), key);
    var cache: ?*History = null;
    if (c.kind(state) == ct.abi.CT_RESOURCE) {
        cache = @ptrCast(@alignCast(c.handle(state, tag) orelse return null));
    }
    if (cache) |r| reuse: {
        const held = r.held;
        const start = held.window.first;
        const had = start + held.window.frames;
        const end = w.first + w.frames;
        const channels = held.channels;
        if (w.rate != held.window.rate or w.first < start or w.first >= had) break :reuse;
        const skip = @as(usize, @intCast(w.first - start)) * channels;
        var answer = held;
        answer.window = w;
        answer.samples = held.samples.? + skip;
        if (end <= had) return answer;
        const total = @as(usize, w.frames) * channels;
        // Replace a resource on growth so the charged cost stays accurate.
        if (total > r.storage.len / 2) break :reuse;
        const more = a.Window{ .first = had, .frames = @intCast(end - had), .rate = w.rate };
        const fresh = take(c, context, more) orelse return null;
        if (!fresh.matches(more)) return null;
        if (fresh.channels != channels or fresh.latency != held.latency) break :reuse;
        const used = @as(usize, @intCast(had - w.first)) * channels;
        const offset = (@intFromPtr(answer.samples.?) - @intFromPtr(r.storage.ptr)) / @sizeOf(f32);
        const dest = if (offset + total <= r.storage.len) r.storage[offset..][0..total] else blk: {
            std.mem.copyForwards(f32, r.storage[0..used], answer.samples.?[0..used]);
            break :blk r.storage[0..total];
        };
        @memcpy(dest[used..], fresh.samples.?[0 .. total - used]);
        answer.samples = dest.ptr;
        r.held = answer;
        return answer;
    }
    var all = take(c, context, w) orelse return null;
    if (!all.matches(w)) return null;
    const n = @as(usize, w.frames) * all.channels;
    if (w.frames < 4096 or n > 1 << 26 or c.state() == null) return all;
    const r = if (cache != null and cache.?.storage.len >= 2 * n) cache.? else History.create(c, key, n) orelse return all;
    @memcpy(r.storage[0..n], all.samples.?[0..n]);
    all.samples = r.storage.ptr;
    r.held = all;
    return all;
}
