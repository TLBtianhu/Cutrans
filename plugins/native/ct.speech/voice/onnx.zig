//! The Chinese and Japanese reading models share the environment returned by
//! ONNX Runtime. Each open has its own paired references to the library and
//! environment. No engine-local lock protects other engines.
const std = @import("std");
const ort = @import("ort");
const Dl = extern struct { fname: ?[*:0]const u8, base: ?*anyopaque, sname: ?[*:0]const u8, addr: ?*anyopaque };
extern "c" fn dladdr(*const anyopaque, *Dl) c_int;
pub const Runtime = struct {
    image: *anyopaque,
    api: *const ort.OrtApi,
    env: *ort.OrtEnv,

    pub fn release(r: Runtime) void {
        r.api.ReleaseEnv.?(r.env);
        _ = std.c.dlclose(r.image);
    }
};

pub fn acquire() !Runtime {
    var info: Dl = undefined;
    if (dladdr(@ptrCast(&acquire), &info) == 0) return error.OnnxRuntimeMissing;
    const dir = std.fs.path.dirname(std.mem.span(info.fname orelse return error.OnnxRuntimeMissing)) orelse ".";
    var buf: [4096]u8 = undefined;
    const path = try std.fmt.bufPrintSentinel(&buf, "{s}/libonnxruntime.dylib", .{dir}, 0);
    const lib = std.c.dlopen(path.ptr, .{ .NOW = true, .LOCAL = true }) orelse return error.OnnxRuntimeMissing;
    errdefer _ = std.c.dlclose(lib);
    const base: *const fn () callconv(.c) [*c]const ort.OrtApiBase = @ptrCast(@alignCast(std.c.dlsym(lib, "OrtGetApiBase") orelse return error.OnnxRuntimeMissing));
    const exports = base();
    if (exports == null) return error.OnnxRuntimeMissing;
    const get = exports.*.GetApi orelse return error.OnnxRuntimeMissing;
    const api = get(ort.ORT_API_VERSION);
    if (api == null or api.*.CreateEnv == null or api.*.ReleaseEnv == null or api.*.ReleaseStatus == null)
        return error.OnnxRuntimeMissing;
    var env: ?*ort.OrtEnv = null;
    if (api.*.CreateEnv.?(ort.ORT_LOGGING_LEVEL_ERROR, "cutrans", &env)) |status| {
        api.*.ReleaseStatus.?(status);
        return error.OnnxRuntimeMissing;
    }
    return .{ .image = lib, .api = api, .env = env orelse return error.OnnxRuntimeMissing };
}
