//! Host services and input metadata supplied for one plugin invocation.
const std = @import("std");
const Directory = @import("../../editing/row_index.zig").Directory;
const Pool = @import("../bridge_pool.zig").Pool;
const S = []const u8;
const V = std.json.Value;

/// A path is relative to this call's immutable logic and borrowed only through
/// the callback. A miss is an observation, too.
pub const Observation = enum { field, presence, count, position, names, tag };

/// A scheduling hint, independent of the sampling request and read trace.
pub const Access = enum(u32) { single = 0, sequence = 1, predicted = 2 };

pub const Output = struct {
    write: *const fn (*anyopaque, S, u64, S) anyerror!void,
    reset: *const fn (*anyopaque) void,
};

pub const Context = struct {
    access: Access = .single,
    user: *anyopaque,
    read: *const fn (*anyopaque, i64, V) anyerror!V,
    available: ?*const fn () usize = null,
    recover: ?*const fn (*anyopaque, S, u64, *u64) anyerror!?V = null,
    stage_point: ?*const fn (*anyopaque, S, u64, S) bool = null,
    appearance_name: ?S = null,
    waiting: ?*const fn (*anyopaque) void = null,
    cancel: ?*const std.atomic.Value(bool) = null,
    stopped: ?*const fn (*anyopaque) bool = null,
    trace: ?*const fn (*anyopaque, S, Observation) anyerror!void = null,
    // Owned by the snapshot pinned by this call, never by a CTV or a plugin.
    rows: ?*const Directory = null,
    message: ?*?[]const u8 = null,
    pool: ?*Pool = null,
    state_key: ?S = null,
    editor: ?S = null,
    view: V = .{ .object = .empty },
    gesture: V = .{ .object = .empty },
    asset_digest: ?*const fn (*anyopaque, i64) anyerror!S = null,
    file_digest: ?*const fn (*anyopaque, S, S, S) anyerror!?[:0]const u8 = null,
    asset: ?*const fn (*anyopaque, i64) anyerror!S = null,
    store: ?*const fn (*anyopaque, S, S) anyerror!i64 = null,
    output: ?Output = null,
    scope: ?@import("leases.zig").Scope = null,
    file: ?*const fn (*anyopaque, S, S, S) anyerror!?[:0]const u8 = null,
    progress: ?*const fn (*anyopaque, f64, S) anyerror!bool = null,
    preview: ?*const fn (*anyopaque) anyerror!V = null,
    format: ?*const fn (*anyopaque, i64) anyerror!S = null,
    catalog: ?*const fn (*anyopaque, i64, S, V) anyerror!V = null,
    selectKeys: ?*const fn (*anyopaque, S, V) anyerror!V = null,

    /// Shared evaluations use stopped to consult all remaining subscribers.
    pub fn cancellation(self: *const Context) @import("../instances.zig").Cancellation {
        return .{ .cancel = self.cancel, .stopped = self.stopped, .user = self.user };
    }
};

pub const Entry = enum { ct_service, ct_validate, ct_locate, ct_render, ct_play, ct_draw, ct_action, ct_interact };

pub const CString = ?[*:0]const u8;
