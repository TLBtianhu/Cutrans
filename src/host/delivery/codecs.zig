//! Only a requested wire encoding resolves a service. Neither the encoder
//! nor the transfer representation belongs to the composition's dependency graph.
const std = @import("std");
const media = @import("media.zig");
const j = @import("../values.zig");
const Modules = @import("../registry/modules.zig").Modules;
const Pool = @import("../execution/bridge_pool.zig").Pool;
const services = @import("../registry/services.zig");
const A = j.A;
const V = j.V;
const S = j.S;

fn clock() u64 {
    var ts: std.c.timespec = undefined;
    if (std.c.clock_gettime(.MONOTONIC, &ts) != 0) return 0;
    return @as(u64, @intCast(ts.sec)) *% std.time.ns_per_s +% @as(u64, @intCast(ts.nsec));
}

// Native resources may register destructors in their own module even if
// only CT_BYTES leaves the call. Drain the pool before releasing that module.
const Invocation = struct {
    pool: Pool = .{},
    binding: ?*services.Binding = null,

    fn deinit(self: *Invocation) void {
        self.pool.deinit();
        if (self.binding) |b| b.release();
    }
};

pub const Codecs = struct {
    modules: ?*Modules = null,
    detail: ?*?S = null,
    // External clients enter without the gate. Keep it just long enough to
    // retain the registry. Resolve, compile, encode and serialize off the gate.
    shared: ?struct {
        gate: ?*std.Io.Mutex,
        io: std.Io,
        cache: *services.Cache,
    } = null,

    fn invoke(c: Codecs, a: A, name: S, input: V, call: *Invocation) !S {
        const pool = &call.pool;
        const registry = c.modules orelse return error.MissingService;
        var why: ?S = null;
        const value = (if (c.shared) |shared| blk: {
            const binding = acquire: {
                if (shared.gate) |gate| gate.lockUncancelable(shared.io);
                defer if (shared.gate) |gate| gate.unlock(shared.io);
                break :acquire shared.cache.acquire(registry, a, name, null, &why) catch |err| break :blk err;
            };
            call.binding = binding;
            break :blk binding.callWithPool(a, input, &why, pool);
        } else services.invokeWithPool(registry, a, name, null, input, &why, pool)) catch |err| {
            if (c.detail) |slot| {
                slot.* = if (why != null and std.mem.startsWith(u8, why.?, name))
                    try a.print("{s} · {s}", .{ why.?, @errorName(err) })
                else
                    try a.print("{s} · {s}", .{ name, why orelse @errorName(err) });
            }
            return err;
        };
        const file = pool.data(value) orelse return error.InvalidEncodedBytes;
        if (file.len == 0) return error.InvalidEncodedBytes;
        return file;
    }

    pub fn image(c: Codecs, a: A, img: media.Image) !V {
        if (img.texture != null and img.rgba.len == 0) {
            const owned = try img.owned();
            defer owned.release();
            const read = try owned.cpu();
            defer read.release();
            return c.image(a, read.image);
        }
        if (!img.valid()) return error.InvalidImageSize;
        const measure = if (std.c.getenv("CUTRANS_MEDIA_TIMING")) |opt| j.eq(std.mem.span(opt), "1") else false;
        const start = if (measure) clock() else 0;
        var call: Invocation = .{};
        defer call.deinit();
        const input = try j.obj(a, .{
            .width = j.int(img.width),
            .height = j.int(img.height),
            .rgba = try call.pool.putBytes(a, img.rgba),
        });
        const file = try c.invoke(a, "encode.png", input, &call);
        const encoded = if (measure) clock() else 0;
        const result = try media.base64(a, file);
        if (measure) {
            const end = clock();
            std.debug.print("CT_PNG {{\"w\":{d},\"h\":{d},\"png_bytes\":{d},\"encode_ns\":{d},\"base64_ns\":{d},\"total_ns\":{d}}}\n", .{ img.width, img.height, file.len, encoded -| start, end -| encoded, end -| start });
        }
        return result;
    }

    pub fn audio(c: Codecs, a: A, sound: media.Audio) !V {
        var call: Invocation = .{};
        defer call.deinit();
        const input = try j.obj(a, .{
            .rate = j.int(sound.rate),
            .channels = j.int(sound.channels),
            .frames = j.int(sound.frames),
            .pcm = try call.pool.putBytes(a, sound.pcm),
        });
        return media.base64(a, try c.invoke(a, "encode.wav", input, &call));
    }
};
