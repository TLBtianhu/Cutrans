//! ABI 49 bridge for projections, players, editors, actions and validation.
//! The caller provides normalized values/requests and resolves actual refs.
//! CT, CTV, borrowed strings and instance tokens belong to one invocation.
const std = @import("std");
const context = @import("bridge/context.zig");
const frame = @import("bridge/frame.zig");
const abi = @import("bridge/abi.zig");
const CT = abi.CT;
const Entry = context.Entry;
const CString = context.CString;
const CTV = frame.CTV;
const Frame = frame.Frame;
const cString = frame.cString;
const Allocator = std.mem.Allocator;
const V = std.json.Value;

pub const Pool = @import("bridge_pool.zig").Pool;
pub const Observation = context.Observation;
pub const Access = context.Access;
pub const Context = context.Context;

/// Only the immutable inputs and CTMemory survive a chunk boundary. Keep
/// their handles outside the allocator reset by the graph. The result is
/// always the original input, so no draft or state needs to be copied out.
pub fn invokeOutput(a: Allocator, chunk: Allocator, ctx: Context, function: *const anyopaque, values: V, request: V, action: []const u8, args: V) !void {
    std.debug.assert(ctx.output != null and ctx.store == null and ctx.trace == null);
    if (ctx.message) |slot| slot.* = null;
    var inputs: Frame = .{ .temp = a, .out = a, .ctx = ctx, .entry = .ct_action, .pool = ctx.pool.? };
    defer inputs.deinit();
    var f: Frame = .{ .temp = chunk, .out = chunk, .ctx = ctx, .entry = .ct_action, .pool = ctx.pool.? };
    defer f.deinit();
    var binding = abi.Binding.init(&f, a);
    const ct = &binding.api;
    ct.* = .{
        .user = &binding,
        .memory = f.scratch.api(),
        .request = try inputs.borrow(request),
        .state = try f.state(),
        .outputWrite = abi.outputWrite,
        .outputReset = abi.outputReset,
    };
    const input = try inputs.borrow(values);
    const act: *const fn (*CT, CString, CTV, CTV) callconv(.c) CTV = @ptrCast(@alignCast(function));
    const result = act(ct, (try cString(a, action)).ptr, input, try inputs.borrow(args));
    if (inputs.failure) |err| return err;
    if (f.failure) |err| return err;
    if (result != input) return error.InvalidOutputResult;
}

/// a is the caller's operation arena. The returned value, diagnostics and
/// snapshots delivered to host callbacks are valid until it is reset. Host
/// callback results must also live in that arena. For ct_interact args is
/// the current event, while the previous gesture lives in ctx.gesture.
pub fn invoke(a: Allocator, ctx: Context, function: *const anyopaque, entry: []const u8, values: V, request: V, action: ?[]const u8, args: V) anyerror!V {
    if (ctx.message) |slot| slot.* = null;
    const operation = std.meta.stringToEnum(Entry, entry) orelse return error.UnsupportedPluginEntry;
    const validating = operation == .ct_validate;
    const editing = operation == .ct_draw or operation == .ct_interact;

    var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer arena.deinit();
    var local: Pool = .{};
    defer local.deinit();
    var f: Frame = .{ .temp = arena.allocator(), .out = a, .ctx = ctx, .entry = operation, .pool = ctx.pool orelse &local };
    // Even a rejected reply must join its pending job before final cleanup.
    defer f.deinit();
    const state = if (validating or editing or operation == .ct_locate or operation == .ct_service) null else try f.state();
    const editor_name = ctx.editor orelse "";
    if (editing and editor_name.len == 0) return error.MissingEditor;
    var binding = abi.Binding.init(&f, f.temp);
    const ct = &binding.api;
    ct.* = .{
        .user = &binding,
        .memory = f.scratch.api(),
        .accessHint = if (operation == .ct_render) @backingInt(ctx.access) else 0,
        .request = if (validating) null else try f.borrow(request),
        .state = state,
        .editor = if (editing) (try cString(f.temp, editor_name)).ptr else null,
    };
    const input = try f.borrow(values);
    // Only values is editable logic. A player receives a projection, whose
    // producing call has already collected the relevant dependencies.
    if (ctx.trace != null and operation != .ct_play) try f.attach(input, "");
    const reply = switch (operation) {
        .ct_action => call: {
            const act: *const fn (*CT, CString, CTV, CTV) callconv(.c) CTV = @ptrCast(@alignCast(function));
            const name = try cString(f.temp, action orelse return error.MissingActionName);
            break :call act(ct, name.ptr, input, try f.borrow(args));
        },
        .ct_draw => call: {
            const draw: *const fn (*CT, CTV, CTV) callconv(.c) CTV = @ptrCast(@alignCast(function));
            break :call draw(ct, input, try f.borrow(ctx.view));
        },
        .ct_interact => call: {
            const interact: *const fn (*CT, CTV, CTV, CTV, CTV) callconv(.c) CTV = @ptrCast(@alignCast(function));
            break :call interact(ct, input, try f.borrow(ctx.view), try f.borrow(args), try f.borrow(ctx.gesture));
        },
        .ct_service, .ct_validate, .ct_locate, .ct_render, .ct_play => call: {
            const evaluate: *const fn (*CT, CTV) callconv(.c) CTV = @ptrCast(@alignCast(function));
            break :call evaluate(ct, input);
        },
    };
    // Nothing asynchronous is allocated or waited on for direct returns.
    // A submitted job is always joined, including malformed plugin replies.
    if (f.deferred) |pending| {
        // A pending author can still have forwarded a subtree without
        // dereferencing any of its leaves. The CTV structure is final now.
        // Trace its origins before publishing the suspended read set.
        if (pending.result == reply and f.failure == null) {
            f.forward(pending.result, null) catch |err| {
                _ = f.reject(err);
            };
            if (ctx.state_key != null and ctx.pool != null) if (state) |cached| {
                f.forward(cached, null) catch |err| {
                    _ = f.reject(err);
                };
            };
        }
        if (f.ctx.waiting) |announce| announce(f.ctx.user);
        try pending.job.complete(&f.ctx, f.out);
        if (pending.result != reply) return error.InvalidPendingResult;
    }
    if (f.failure) |err| return err;
    if (validating) {
        const reason = reply orelse return .null;
        if (reason.value != .string) return error.InvalidValidationResult;
        if (ctx.message) |slot| slot.* = try a.dupe(u8, reason.value.string);
        return error.PluginValidationFailed;
    }
    const result = reply orelse return error.MissingPluginResult;
    if (operation == .ct_action and result.value != .object) return error.InvalidActionResult;
    if (operation == .ct_locate and result.value != .array) return error.InvalidLocationResult;
    if (operation == .ct_interact and result.value != .object) return error.InvalidInteractionResult;
    // A draft returns the same unchanged siblings that it received. Preserve
    // that distinction from a projection or a copy to a different destination.
    if (ctx.trace != null and f.deferred == null) {
        if (operation == .ct_interact) {
            try result.expand();
            const map = result.value.object;
            for (map.keys(), map.values()) |name, child| {
                try f.forward(child, if (std.mem.eql(u8, name, "values")) input else null);
            }
        } else try f.forward(result, if (operation == .ct_action) input else null);
    }
    const output = try f.snapshot(result);
    if (operation == .ct_action or operation == .ct_interact or operation == .ct_locate) try f.pool.requireJson(output);
    if (state) |cached| {
        if (ctx.state_key) |name| {
            if (ctx.pool != null and (cached.value.object.count() != 0 or f.pool.states.contains(name))) {
                if (f.deferred == null) try f.forward(cached, null);
                try f.pool.saveState(a, name, try f.snapshot(cached));
            }
        }
    }
    return output;
}

test {
    _ = @import("bridge/invoke_test.zig");
    _ = @import("bridge/leases_test.zig");
    _ = @import("bridge/observations_test.zig");
}
