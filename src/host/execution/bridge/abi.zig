//! The host implementation of the plugin callback table. All callbacks
//! return across the C boundary before an error can unwind the invocation.
const std = @import("std");
const frame = @import("frame.zig");
const completion = @import("completion.zig");
const instances = @import("../instances.zig");
const Scope = @import("leases.zig").Scope;
const CString = @import("context.zig").CString;
const CTV = frame.CTV;
const Node = frame.Node;
const Frame = frame.Frame;
const Payload = frame.Payload;
const cString = frame.cString;
const Start = completion.Start;
const Join = completion.Join;
const ResourceCallback = @import("../bridge_pool.zig").Callback;
const S = []const u8;

// Mirrors sdk/api/Cutrans.h in declaration order. Typed private pointers have
// the same C ABI as opaque handles. Output slots exist only for a file export.
pub const CT = extern struct {
    abi: u32 = 49,
    user: *Binding,
    request: CTV,
    state: CTV,
    kind: *const fn (CTV) callconv(.c) Kind = kind,
    get: *const fn (CTV, CString) callconv(.c) CTV = get,
    at: *const fn (CTV, usize) callconv(.c) CTV = at,
    count: *const fn (CTV) callconv(.c) usize = count,
    number: *const fn (CTV) callconv(.c) f64 = number,
    text: *const fn (CTV) callconv(.c) CString = text,
    data: *const fn (CTV, ?*usize) callconv(.c) ?*const anyopaque = data,
    num: *const fn (*CT, f64) callconv(.c) CTV = num,
    boolean: *const fn (*CT, c_int) callconv(.c) CTV = boolean,
    str: *const fn (*CT, CString) callconv(.c) CTV = str,
    object: *const fn (*CT) callconv(.c) CTV = object,
    array: *const fn (*CT) callconv(.c) CTV = array,
    clone: *const fn (*CT, CTV) callconv(.c) CTV = clone,
    put: *const fn (*CT, CTV, CString, CTV) callconv(.c) void = put,
    append: *const fn (*CT, CTV, CTV) callconv(.c) void = append,
    set: *const fn (*CT, CTV, usize, CTV) callconv(.c) void = set,
    buffer: *const fn (*CT, usize, ?*?*anyopaque) callconv(.c) CTV = buffer,
    read: *const fn (*CT, u64, CTV) callconv(.c) CTV = read,
    asset: *const fn (*CT, u64) callconv(.c) CTV = asset,
    store: *const fn (*CT, CString, CTV) callconv(.c) u64 = store,
    symbol: *const fn (*CT, CString, CString, ?*?*CT) callconv(.c) ?*anyopaque = symbol,
    fail: *const fn (*CT, CString) callconv(.c) CTV = fail,
    progress: *const fn (*CT, f64, CString) callconv(.c) c_int = progress,
    resource: *const fn (*CT, CString, ?*anyopaque, usize, ResourceCallback, ResourceCallback) callconv(.c) CTV = resource,
    handle: *const fn (*CT, CTV, CString) callconv(.c) ?*anyopaque = handle,
    key: *const fn (CTV, usize) callconv(.c) CString = key,
    preview: *const fn (*CT) callconv(.c) CTV = preview,
    format: *const fn (*CT, u64) callconv(.c) CString = format,
    catalog: *const fn (*CT, u64, CString) callconv(.c) CTV = catalog,
    editor: CString = null,
    selectKeys: *const fn (*CT, CString, CTV) callconv(.c) CTV = selectKeys,
    catalogQuery: *const fn (*CT, u64, CString, CTV) callconv(.c) CTV = catalogQuery,
    file: *const fn (*CT, CString, CString) callconv(.c) CString = file,
    byKey: *const fn (CTV, CString) callconv(.c) CTV = byKey,
    setByKey: *const fn (*CT, CTV, CString, CTV) callconv(.c) void = setByKey,
    pending: *const fn (*CT, CTV, ?*anyopaque, ?Start, ?Join) callconv(.c) CTV = pending,
    deviceHandle: *const fn (*CT, CTV, CString) callconv(.c) ?*anyopaque = deviceHandle,
    ephemeral: *const fn (*CT) callconv(.c) void = ephemeral,
    cacheAvailable: *const fn (*CT) callconv(.c) usize = cacheAvailable,
    restore: *const fn (*CT, CString, u64, ?*u64) callconv(.c) CTV = restore,
    checkpoint: *const fn (*CT, CString, u64, CTV) callconv(.c) c_int = checkpoint,
    appearance: *const fn (*CT) callconv(.c) CTV = appearance,
    accessHint: u32 = 0,
    acquireInstance: *const fn (*CT, CString, CString, ?[*]const u8, usize, u32, usize, ?*anyopaque, ?instances.Create, ?instances.Destroy, ?instances.Shrink, ?*?*anyopaque, ?*u32) callconv(.c) ?*anyopaque = acquireInstance,
    releaseInstance: *const fn (*CT, ?*anyopaque) callconv(.c) void = releaseInstance,
    assetDigest: *const fn (*CT, u64) callconv(.c) CString = assetDigest,
    fileDigest: *const fn (*CT, CString, CString) callconv(.c) CString = fileDigest,
    cancelled: *const fn (*CT) callconv(.c) c_int = cancelled,
    memory: *@import("../memory.zig").Memory,
    outputWrite: ?*const fn (*CT, CString, u64, ?[*]const u8, usize) callconv(.c) c_int = null,
    outputReset: ?*const fn (*CT) callconv(.c) c_int = null,
    linked: *const fn (*CT, CString) callconv(.c) ?*CT = linked,
};

/// One operation, one frame. Only package identity varies between calls.
/// No ambient "current plugin" to restore on a return or a nested callback.
/// Output actions allocate bindings outside the resettable chunk arena.
pub const Binding = struct {
    frame: *Frame,
    scope: ?Scope,
    allocator: std.mem.Allocator,
    api: CT = undefined,
    root: ?*Binding = null,
    next: ?*Binding = null,

    pub fn init(f: *Frame, allocator: std.mem.Allocator) Binding {
        return .{ .frame = f, .scope = f.ctx.scope, .allocator = allocator };
    }

    fn bind(self: *Binding, target: Scope) !*CT {
        const root = self.root orelse self;
        var cursor: ?*Binding = root;
        while (cursor) |item| : (cursor = item.next) {
            const current = item.scope.?;
            if (std.mem.eql(u8, current.caller, target.caller) and
                std.mem.eql(u8, current.image, target.image)) return &item.api;
        }
        const child = try root.allocator.create(Binding);
        child.* = .{
            .frame = root.frame,
            .scope = target,
            .allocator = root.allocator,
            .api = root.api,
            .root = root,
            .next = root.next,
        };
        child.api.user = child;
        root.next = child;
        return &child.api;
    }
};

pub fn outputWrite(ct: *CT, name: CString, offset: u64, data_ptr: ?[*]const u8, len: usize) callconv(.c) c_int {
    const f = ct.user.frame;
    if (f.failure != null or cancelled(ct) != 0) return 0;
    if (name == null or (len != 0 and data_ptr == null) or len > std.math.maxInt(i64)) {
        _ = f.reject(error.InvalidOutputBuffer);
        return 0;
    }
    const bytes = if (len == 0) "" else data_ptr.?[0..len];
    f.ctx.output.?.write(f.ctx.user, std.mem.span(name.?), offset, bytes) catch |err| {
        _ = f.reject(err);
        return 0;
    };
    return 1;
}

pub fn outputReset(ct: *CT) callconv(.c) c_int {
    const f = ct.user.frame;
    if (f.failure != null or cancelled(ct) != 0) return 0;
    f.leases.releaseAll();
    f.leases = .{};
    f.ctx.output.?.reset(f.ctx.user);
    const state = f.state() catch |err| {
        _ = f.reject(err);
        return 0;
    };
    var cursor: ?*Binding = ct.user.root orelse ct.user;
    while (cursor) |item| : (cursor = item.next) item.api.state = state;
    return 1;
}

fn cancelled(ct: *CT) callconv(.c) c_int {
    const f = ct.user.frame;
    if (f.failure) |err| return @intFromBool(err == error.Cancelled);
    if (!f.ctx.cancellation().cancelled()) return 0;
    _ = f.reject(error.Cancelled);
    return 1;
}

fn acquireInstance(ct: *CT, provider: CString, category: CString, bytes: ?[*]const u8, len: usize, mode: u32, hint_bytes: usize, arg: ?*anyopaque, create: ?instances.Create, destroy: ?instances.Destroy, shrink: ?instances.Shrink, object_out: ?*?*anyopaque, status: ?*u32) callconv(.c) ?*anyopaque {
    if (status) |s| s.* = @backingInt(instances.Status.invalid);
    const out = object_out orelse return null;
    out.* = null;
    const f = ct.user.frame;
    if (f.failure) |err| {
        if (err == error.Cancelled) {
            if (status) |s| s.* = @backingInt(instances.Status.cancelled);
        }
        return null;
    }
    const scope = ct.user.scope orelse {
        if (status) |s| s.* = @backingInt(instances.Status.unavailable);
        return null;
    };
    const owner = scope.provider(if (provider) |name| std.mem.span(name) else null) orelse {
        _ = f.reject(error.UndeclaredDependency);
        return null;
    };
    if (len > instances.max_key) return null;
    var stop = f.ctx.cancellation();
    // Only cancellation observed by this builder can abandon an attempt.
    // A later job.cancel must not turn a genuine build failure into a retry.
    stop.observed = &f.failure;
    const lease = instances.acquireCancelable(.{
        .provider = owner.name,
        .digest = &owner.digest,
        .packages = owner.packages,
        .kind = std.mem.span(category orelse return null),
        .key = if (len == 0) "" else (bytes orelse return null)[0..len],
        .mode = mode,
        .hint_bytes = hint_bytes,
        .shrink = shrink,
        .status = status,
    }, owner.pin, arg, create orelse return null, destroy orelse return null, stop) orelse {
        if (stop.cancelled()) {
            if (status) |s| s.* = @backingInt(instances.Status.cancelled);
            _ = f.reject(error.Cancelled);
        }
        return null;
    };
    const token = f.leases.add(f.temp, lease) orelse {
        if (status) |s| s.* = @backingInt(instances.Status.unavailable);
        return null;
    };
    out.* = lease.object;
    return token;
}

fn releaseInstance(ct: *CT, token: ?*anyopaque) callconv(.c) void {
    ct.user.frame.leases.release(token orelse return);
}

const Kind = enum(c_int) { none, boolean, number, string, object, array, bytes, resource };
fn kind(value: CTV) callconv(.c) Kind {
    if (value) |node| node.observe(.tag);
    return rawKind(value);
}
fn rawKind(value: CTV) Kind {
    return switch ((value orelse return .none).value) {
        .none => .none,
        .boolean => .boolean,
        .integer, .float => .number,
        .string => .string,
        .object => .object,
        .array => .array,
        .bytes => .bytes,
        .resource => .resource,
    };
}
fn get(value: CTV, name: CString) callconv(.c) CTV {
    const node = value orelse return null;
    if (node.value != .object) {
        node.observe(.tag);
        return null;
    }
    const k = std.mem.span(name orelse return null);
    const child = node.field(k);
    if (node.origin) |src| {
        if (!node.writable or src.input.value.object.get(k) == child) src.named(child, k, false);
    }
    return child;
}
fn at(value: CTV, index: usize) callconv(.c) CTV {
    const node = value orelse return null;
    if (node.value != .array) {
        node.observe(.tag);
        return null;
    }
    if (node.origin) |src| {
        src.indexed(src.input.item(index), index);
    }
    return node.item(index);
}

fn keyedIndex(node: *Node, id: S) ?usize {
    const src = node.origin orelse {
        if (node.borrowed) |b| {
            if (node.sharedIndex(b.frame.ctx.rows)) |index| return index.find(id);
        }
        return node.find(id);
    };
    const i = src.rowIndex(id) catch |err| {
        _ = src.frame.reject(err);
        return null;
    };
    src.named(if (i) |j| src.input.item(j) else null, id, true);
    return if (node.writable) node.find(id) else i;
}

fn byKey(value: CTV, name: CString) callconv(.c) CTV {
    const node = value orelse return null;
    const id = std.mem.span(name orelse return null);
    if (id.len == 0) return null;
    if (node.value != .array) {
        node.observe(.tag);
        return null;
    }
    const i = keyedIndex(node, id) orelse return null;
    return node.item(i);
}

fn setByKey(ct: *CT, value: CTV, name: CString, child: CTV) callconv(.c) void {
    const f = ct.user.frame;
    const id = if (name) |s| std.mem.span(s) else "";
    const key_id = if (child) |v| v.rowKey() orelse "" else "";
    if (value == null or value.?.value != .array or id.len == 0 or !std.mem.eql(u8, id, key_id)) {
        _ = f.reject(error.InvalidPluginArrayWrite);
        return;
    }
    const i = keyedIndex(value.?, id) orelse {
        _ = f.reject(error.InvalidPluginIndex);
        return;
    };
    f.modify(value, child, .{ .set = i }) catch |err| {
        _ = f.reject(err);
    };
}
fn count(value: CTV) callconv(.c) usize {
    if (value) |node| node.observe(.count);
    return (value orelse return 0).len();
}
fn number(value: CTV) callconv(.c) f64 {
    if (value) |node| node.observe(.field);
    return switch ((value orelse return 0).value) {
        .boolean => |b| if (b) 1 else 0,
        .integer => |n| @floatFromInt(n),
        .float => |n| n,
        else => 0,
    };
}
fn text(value: CTV) callconv(.c) CString {
    if (value) |node| node.observe(.field);
    return if (rawKind(value) == .string) value.?.value.string.ptr else null;
}
fn key(value: CTV, index: usize) callconv(.c) CString {
    const node = value orelse return null;
    if (node.value != .object) {
        node.observe(.tag);
        return null;
    }
    node.observe(.names);
    if (node.borrowed) |b| {
        return b.keyAt(node.original.?.object.keys(), index) catch |err| {
            _ = b.frame.reject(err);
            return null;
        };
    }
    const map = &node.value.object;
    if (index >= map.count()) return null;
    if (!node.sorted) {
        const Order = struct {
            keys: []const []const u8,
            pub fn lessThan(order: @This(), i: usize, j: usize) bool {
                return std.mem.lessThan(u8, order.keys[i], order.keys[j]);
            }
        };
        map.sortUnstable(Order{ .keys = map.keys() });
        node.sorted = true;
    }
    return @ptrCast(map.keys()[index].ptr); // keys always allocated by cString
}
fn data(value: CTV, len: ?*usize) callconv(.c) ?*const anyopaque {
    if (value) |node| node.observe(.field);
    const bytes: []const u8 = if (rawKind(value) == .bytes) value.?.value.bytes else &.{};
    if (len) |out| out.* = bytes.len;
    return if (bytes.len > 0) bytes.ptr else null;
}
fn num(ct: *CT, n: f64) callconv(.c) CTV {
    if (!std.math.isFinite(n)) return ct.user.frame.reject(error.InvalidPluginNumber);
    return ct.user.frame.make(.{ .float = n }, false) catch |err| ct.user.frame.reject(err);
}
fn boolean(ct: *CT, n: c_int) callconv(.c) CTV {
    return ct.user.frame.make(.{ .boolean = n != 0 }, false) catch |err| ct.user.frame.reject(err);
}
fn str(ct: *CT, s: CString) callconv(.c) CTV {
    const f = ct.user.frame;
    const bytes = std.mem.span(s orelse return f.reject(error.InvalidPluginString));
    const copy = cString(f.temp, bytes) catch |err| return f.reject(err);
    return f.make(.{ .string = copy }, false) catch |err| f.reject(err);
}
fn object(ct: *CT) callconv(.c) CTV {
    return ct.user.frame.make(.{ .object = .empty }, true) catch |err| ct.user.frame.reject(err);
}
fn array(ct: *CT) callconv(.c) CTV {
    return ct.user.frame.make(.{ .array = .empty }, true) catch |err| ct.user.frame.reject(err);
}
fn clone(ct: *CT, value: CTV) callconv(.c) CTV {
    const f = ct.user.frame;
    const source = value orelse return f.reject(error.InvalidPluginClone);
    source.expand() catch |err| return f.reject(err);
    const copy: Payload = switch (source.value) {
        .object => |map| .{ .object = map.clone(f.temp) catch |err| return f.reject(err) },
        .array => |list| .{ .array = list.clone(f.temp) catch |err| return f.reject(err) },
        else => return f.reject(error.InvalidPluginClone),
    };
    const result = f.make(copy, true) catch |err| return f.reject(err);
    result.origin = value.?.origin;
    return result;
}
fn put(ct: *CT, dest: CTV, name: CString, child: CTV) callconv(.c) void {
    ct.user.frame.modify(dest, child, .{ .put = name }) catch |err| {
        _ = ct.user.frame.reject(err);
    };
}
fn append(ct: *CT, dest: CTV, child: CTV) callconv(.c) void {
    ct.user.frame.modify(dest, child, .append) catch |err| {
        _ = ct.user.frame.reject(err);
    };
}
fn set(ct: *CT, dest: CTV, index: usize, child: CTV) callconv(.c) void {
    // Positional replacement must still verify which row occupied the slot.
    if (dest) |d| if (d.origin != null) {
        _ = at(dest, index);
    };
    ct.user.frame.modify(dest, child, .{ .set = index }) catch |err| {
        _ = ct.user.frame.reject(err);
    };
}
fn buffer(ct: *CT, len: usize, writable: ?*?*anyopaque) callconv(.c) CTV {
    const f = ct.user.frame;
    const out = writable orelse return f.reject(error.InvalidPluginBuffer);
    out.* = null;
    // Preserve C malloc alignment for scratch buffers used as typed arrays.
    if (len > std.math.maxInt(isize) / 2) return f.reject(error.InvalidPluginBuffer);
    const allocator = if (f.ctx.pool != null or f.ctx.store != null) f.out else f.temp;
    const bytes = f.pool.buffer(allocator, len) catch |err| return f.reject(err);
    const result = f.make(.{ .bytes = bytes }, false) catch |err| return f.reject(err);
    if (len != 0) out.* = bytes.ptr;
    return result;
}

fn read(ct: *CT, id: u64, request: CTV) callconv(.c) CTV {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    const ref = reference(f, id) catch |err| return f.reject(err);
    const req = request orelse ct.request;
    if (kind(req) != .object) return f.reject(error.InvalidPluginRequest);
    const snapshot = f.query(req) catch |err| return f.reject(err);
    const result = f.ctx.read(f.ctx.user, ref, snapshot) catch |err| return f.reject(err);
    return f.borrow(result) catch |err| f.reject(err);
}
fn fail(ct: *CT, message: CString) callconv(.c) CTV {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    const msg = std.mem.span(message orelse return f.reject(error.InvalidPluginString));
    if (!std.unicode.utf8ValidateSlice(msg)) return f.reject(error.InvalidPluginString);
    if (f.ctx.message) |slot| slot.* = f.out.dupe(u8, msg) catch |err| return f.reject(err);
    return f.reject(error.PluginFailed);
}
fn progress(ct: *CT, fraction: f64, message: CString) callconv(.c) c_int {
    const f = ct.user.frame;
    if (f.failure != null) return 0;
    if (f.entry == .ct_locate or f.entry == .ct_validate) {
        _ = f.reject(if (f.entry == .ct_locate) error.InvalidLocationCallback else error.InvalidValidationCallback);
        return 0;
    }
    const msg = if (message) |s| std.mem.span(s) else "";
    if (!(fraction >= 0 and fraction <= 1) or !std.unicode.utf8ValidateSlice(msg)) {
        _ = f.reject(error.InvalidPluginProgress);
        return 0;
    }
    if (f.ctx.progress) |notify| {
        const keep_going = notify(f.ctx.user, fraction, msg) catch |err| {
            _ = f.reject(err);
            return 0;
        };
        if (!keep_going) {
            _ = f.reject(error.Cancelled);
            return 0;
        }
    }
    return 1;
}

fn unsupported(ct: *CT, comptime name: []const u8) CTV {
    const f = ct.user.frame;
    if (f.failure == null) {
        if (f.ctx.message) |slot| slot.* = "当前调用不支持 " ++ name;
    }
    return f.reject(error.UnsupportedPluginCallback);
}

fn required(name: CString) !S {
    const s = std.mem.span(name orelse return error.InvalidPluginString);
    if (s.len == 0 or !std.unicode.utf8ValidateSlice(s)) return error.InvalidPluginString;
    return s;
}

fn reference(f: *Frame, id: u64) !i64 {
    try f.canRead();
    if (id == 0 or id > 9007199254740991) return error.InvalidPluginReference;
    return @intCast(id);
}

fn assetDigest(ct: *CT, id: u64) callconv(.c) CString {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    const result = resolveAssetDigest(f, id) catch |err| {
        _ = f.reject(err);
        return null;
    };
    return result.ptr;
}

fn resolveAssetDigest(f: *Frame, id: u64) ![:0]const u8 {
    const ref = try reference(f, id);
    const resolve = f.ctx.asset_digest orelse return error.UnsupportedPluginCallback;
    return cString(f.temp, try resolve(f.ctx.user, ref));
}

fn asset(ct: *CT, id: u64) callconv(.c) CTV {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    const ref = reference(f, id) catch |err| return f.reject(err);
    const resolve = f.ctx.asset orelse return unsupported(ct, "asset");
    const bytes = resolve(f.ctx.user, ref) catch |err| return f.reject(err);
    return f.make(.{ .bytes = bytes }, false) catch |err| f.reject(err);
}

fn stage(f: *Frame, title: CString, value: CTV) !u64 {
    if (f.entry != .ct_action and f.entry != .ct_interact) return error.InvalidStoreCallback;
    if (kind(value) != .bytes) return error.InvalidPluginBuffer;
    const write = f.ctx.store orelse return error.UnsupportedPluginCallback;
    const id = try write(f.ctx.user, try f.out.dupe(u8, try required(title)), value.?.value.bytes);
    if (id <= 0 or id > 9007199254740991) return error.InvalidPluginReference;
    return @intCast(id);
}

fn store(ct: *CT, title: CString, value: CTV) callconv(.c) u64 {
    const f = ct.user.frame;
    if (f.failure != null) return 0;
    return stage(f, title, value) catch |err| {
        _ = f.reject(err);
        return 0;
    };
}

fn findSymbol(call: *Binding, package: CString, entry: CString, bound: ?*?*CT) !*anyopaque {
    const result = bound orelse return error.MissingBoundCall;
    const scope = call.scope orelse return error.UnsupportedPluginCallback;
    const imported = try scope.imported(try required(package), try required(entry));
    result.* = try call.bind(imported.scope);
    return @constCast(imported.address);
}

fn symbol(ct: *CT, package: CString, entry: CString, bound: ?*?*CT) callconv(.c) ?*anyopaque {
    const f = ct.user.frame;
    if (bound) |result| result.* = null;
    if (f.failure != null) return null;
    return findSymbol(ct.user, package, entry, bound) catch |err| {
        _ = f.reject(err);
        return null;
    };
}

fn findLink(call: *Binding, package: CString) !*CT {
    const scope = call.scope orelse return error.UnsupportedPluginCallback;
    return call.bind(try scope.linked(try required(package)));
}

fn linked(ct: *CT, package: CString) callconv(.c) ?*CT {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    return findLink(ct.user, package) catch |err| {
        _ = f.reject(err);
        return null;
    };
}

fn resource(ct: *CT, name: CString, native: ?*anyopaque, cost: usize, release: ResourceCallback, wait: ResourceCallback) callconv(.c) CTV {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    if (f.entry == .ct_locate) return f.reject(error.InvalidLocationCallback);
    const tag = required(name) catch |err| return f.reject(err);
    const ptr = native orelse return f.reject(error.InvalidResourceHandle);
    // Do all fallible work before the ownership transfer. If resource()
    // returns NULL the author still owns the native handle.
    const node = f.make(.none, false) catch |err| return f.reject(err);
    const allocator = if (f.ctx.pool != null) f.out else f.temp;
    const r = f.pool.own(allocator, tag, ptr, cost, release, wait) catch |err| return f.reject(err);
    node.value = .{ .resource = r };
    return node;
}

fn deviceHandle(ct: *CT, value: CTV, name: CString) callconv(.c) ?*anyopaque {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    if (f.entry == .ct_locate) return f.reject(error.InvalidLocationCallback);
    const tag = required(name) catch |err| return f.reject(err);
    if (kind(value) != .resource) return f.reject(error.InvalidResourceType);
    const r = value.?.value.resource;
    if (!std.mem.eql(u8, r.name, tag)) return f.reject(error.InvalidResourceType);
    return r.native;
}

fn ephemeral(ct: *CT) callconv(.c) void {
    const f = ct.user.frame;
    if (f.entry != .ct_render) {
        _ = f.reject(error.InvalidRenderCallback);
        return;
    }
    f.pool.ephemeral = true;
}

fn cacheAvailable(ct: *CT) callconv(.c) usize {
    return if (ct.user.frame.ctx.available) |query| query() else 0;
}

fn restore(ct: *CT, name: CString, position: u64, found: ?*u64) callconv(.c) CTV {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    if (f.entry != .ct_render) return f.reject(error.InvalidRenderCallback);
    const recover = f.ctx.recover orelse return null;
    const series = required(name) catch return null;
    if (series.len > 128) return null;
    const result = recover(f.ctx.user, series, position, found orelse return null) catch |err| return f.reject(err);
    return f.borrow(result orelse return null) catch |err| f.reject(err);
}

fn checkpoint(ct: *CT, name: CString, position: u64, value: CTV) callconv(.c) c_int {
    const f = ct.user.frame;
    if (f.failure != null) return 0;
    if (f.entry != .ct_render) {
        _ = f.reject(error.InvalidRenderCallback);
        return 0;
    }
    const offer = f.ctx.stage_point orelse return 0;
    const series = required(name) catch return 0;
    if (series.len > 128 or kind(value) != .bytes) return 0;
    const bytes = value.?.value.bytes;
    if (bytes.len == 0 or bytes.len > 1 << 20) return 0;
    return @intFromBool(offer(f.ctx.user, series, position, bytes));
}

fn appearance(ct: *CT) callconv(.c) CTV {
    const f = ct.user.frame;
    if (f.entry != .ct_draw or f.failure != null) return null;
    return f.borrow(.{ .string = f.ctx.appearance_name orelse "light" }) catch |err| f.reject(err);
}

fn handle(ct: *CT, value: CTV, name: CString) callconv(.c) ?*anyopaque {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    if (f.entry == .ct_locate) return f.reject(error.InvalidLocationCallback);
    const tag = required(name) catch |err| return f.reject(err);
    if (kind(value) != .resource) return f.reject(error.InvalidResourceType);
    return value.?.value.resource.handle(tag) catch |err| f.reject(err);
}

fn preview(ct: *CT) callconv(.c) CTV {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    if (f.entry != .ct_draw) return f.reject(error.InvalidPreviewCallback);
    if (f.projection) |p| return p;
    const project = f.ctx.preview orelse return unsupported(ct, "preview");
    const value = project(f.ctx.user) catch |err| return f.reject(err);
    f.projection = f.borrow(value) catch |err| return f.reject(err);
    return f.projection;
}

fn refFormat(f: *Frame, id: u64) !CString {
    const ref = try reference(f, id);
    const resolve = f.ctx.format orelse return error.UnsupportedPluginCallback;
    return (try cString(f.temp, try resolve(f.ctx.user, ref))).ptr;
}

fn format(ct: *CT, id: u64) callconv(.c) CString {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    return refFormat(f, id) catch |err| {
        _ = f.reject(err);
        return null;
    };
}

fn catalog(ct: *CT, id: u64, collection: CString) callconv(.c) CTV {
    return catalogQuery(ct, id, collection, null);
}

fn selectKeys(ct: *CT, path: CString, query: CTV) callconv(.c) CTV {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    f.canRead() catch |err| return f.reject(err);
    const select = f.ctx.selectKeys orelse return unsupported(ct, "selectKeys");
    const name = required(path) catch |err| return f.reject(err);
    const stable = f.out.dupe(u8, name) catch |err| return f.reject(err);
    const snapshot = f.query(query) catch |err| return f.reject(err);
    const result = select(f.ctx.user, stable, snapshot) catch |err| return f.reject(err);
    return f.borrow(result) catch |err| f.reject(err);
}

/// NULL without a failure means that the file is not installed. The plugin
/// can say what it needs in its own words.
fn file(ct: *CT, package: CString, path: CString) callconv(.c) CString {
    return resolveFile(ct, package, path, ct.user.frame.ctx.file);
}

fn fileDigest(ct: *CT, package: CString, path: CString) callconv(.c) CString {
    return resolveFile(ct, package, path, ct.user.frame.ctx.file_digest);
}

fn resolveFile(ct: *CT, package: CString, path: CString, lookup: @TypeOf(ct.user.frame.ctx.file)) CString {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    if (f.entry == .ct_validate) {
        _ = f.reject(error.InvalidValidationCallback);
        return null;
    }
    const resolve = lookup orelse {
        _ = unsupported(ct, "file");
        return null;
    };
    const name = if (package) |p| std.mem.span(p) else "";
    const scope = ct.user.scope orelse {
        _ = f.reject(error.UnsupportedPluginCallback);
        return null;
    };
    const found = resolve(f.ctx.user, scope.caller, name, std.mem.span(path orelse "")) catch |err| {
        _ = f.reject(err);
        return null;
    };
    return if (found) |text_| text_.ptr else null;
}

fn catalogQuery(ct: *CT, id: u64, collection: CString, query: CTV) callconv(.c) CTV {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    const ref = reference(f, id) catch |err| return f.reject(err);
    const resolve = f.ctx.catalog orelse return unsupported(ct, "catalogQuery");
    const name = required(collection) catch |err| return f.reject(err);
    const stable = f.out.dupe(u8, name) catch |err| return f.reject(err);
    const snapshot = f.query(query) catch |err| return f.reject(err);
    const result = resolve(f.ctx.user, ref, stable, snapshot) catch |err| return f.reject(err);
    return f.borrow(result) catch |err| f.reject(err);
}

fn pending(ct: *CT, result: CTV, user: ?*anyopaque, start: ?Start, join: ?Join) callconv(.c) CTV {
    const f = ct.user.frame;
    if (f.failure != null) return null;
    if (f.entry != .ct_render or f.deferred != null or result == null or start == null or join == null)
        return f.reject(error.InvalidPendingResult);
    f.deferred = .{ .result = result.?, .job = .{ .user = user, .start = start.?, .join = join.? } };
    return result;
}
