//! Zig interface to the call table. pack.py generates cutrans_abi for the target.
pub const audio = @import("audio/root.zig");
pub const Region = @import("media/Region.zig").Region;
pub const Signal = @import("media/Signal.zig").Signal;
pub const MediaLocation = @import("media/Location.zig");
pub const Layers = @import("Layers.zig");
pub const Canvas = @import("Canvas.zig");
pub const Frontend = @import("Frontend.zig");
pub const Workspace = @import("Workspace.zig");
pub const abi = @import("cutrans_abi");
pub const abi_version = abi.CT_ABI_VERSION;
pub const CT = abi.CT;
pub const Completion = abi.CTCompletion;
pub const Value = abi.CTV;
pub const String = [*:0]const u8;
const std = @import("std");

pub fn equal(a: String, b: []const u8) bool {
    return std.mem.eql(u8, std.mem.span(a), b);
}

pub const AccessHint = enum {
    single,
    sequence,
    predicted,
};

/// An additional reference to storage. It does not keep the allocator alive.
pub const Storage = extern struct {
    context: ?*anyopaque,
    release: *const fn (?*const anyopaque) callconv(.c) void,

    pub fn drop(s: *Storage) void {
        s.release(s.context);
    }
};

/// Memory is owned by a call (through join) or an instance (through drop).
/// A provider can wrap this table and forward only backing storage.
pub const Memory = extern struct {
    context: ?*anyopaque,
    alloc: *const fn (?*anyopaque, usize, usize) callconv(.c) ?*anyopaque,
    free: *const fn (?*anyopaque, ?*anyopaque) callconv(.c) void,
    external: *const fn (?*anyopaque, usize, u32) callconv(.c) ?*anyopaque,
    retain: *const fn (?*anyopaque, ?*anyopaque) callconv(.c) ?*Storage,

    /// Take a separate reference while the original allocation is live.
    pub fn hold(m: *Memory, token: *anyopaque) ?*Storage {
        return m.retain(m.context, token);
    }

    pub const Cost = enum(u32) { known, estimate, unknown };
    pub const Ticket = struct {
        memory: *Memory,
        token: *anyopaque,
        pub fn release(t: Ticket) void {
            t.memory.free(t.memory.context, t.token);
        }
    };

    /// Give back the owner reference without poisoning bytes still in use.
    pub fn give(m: *Memory, ptr: *anyopaque) void {
        m.free(m.context, ptr);
    }

    pub fn account(m: *Memory, bytes: usize, kind: Cost) ?Ticket {
        return .{ .memory = m, .token = m.external(m.context, bytes, @intFromEnum(kind)) orelse return null };
    }

    pub fn allocator(m: *Memory) std.mem.Allocator {
        return .{ .ptr = m, .vtable = &.{ .alloc = allocate, .free = deallocate, .resize = std.mem.Allocator.noResize, .remap = std.mem.Allocator.noRemap } };
    }

    fn allocate(ptr: *anyopaque, len: usize, alignment: std.mem.Alignment, _: usize) ?[*]u8 {
        const m: *Memory = @ptrCast(@alignCast(ptr));
        return @ptrCast(m.alloc(m.context, len, alignment.toByteUnits()) orelse return null);
    }

    fn deallocate(ptr: *anyopaque, buf: []u8, _: std.mem.Alignment, _: usize) void {
        const m: *Memory = @ptrCast(@alignCast(ptr));
        m.free(m.context, buf.ptr);
    }
    comptime {
        if (@sizeOf(abi.CTMemory) != @sizeOf(Memory) or @sizeOf(abi.CTStorage) != @sizeOf(Storage)) @compileError("CTMemory layout mismatch");
    }
};

pub const Instance = struct {
    provider: ?String = null,
    kind: String,
    key: []const u8,
    mode: enum(u32) { shared = 0, exclusive = 1 } = .shared,
    hint_bytes: usize = 0,
    shrink: ?*const fn (?*anyopaque, *Memory) callconv(.c) void = null,
};
pub const Lease = struct {
    raw: *CT,
    token: *anyopaque,
    object: *anyopaque,

    pub fn release(self: Lease) void {
        self.raw.releaseInstance.?(self.raw, self.token);
    }
};

/// A provider owns the concrete object and its methods. Only the opaque
/// lease crosses a package boundary. T.init(memory, args) is fallible.
/// T.deinit(memory) releases any non-memory resources before owner teardown.
pub fn Pool(comptime T: type, comptime Args: type) type {
    return struct {
        lease: Lease,
        item: *T,
        const Self = @This();

        pub fn borrow(c: Call, spec: Instance, args: Args) ?Self {
            var input = args;
            var options = spec;
            if (@hasDecl(T, "shrink")) options.shrink = shrinkObject;
            const l = c.acquire(options, if (@sizeOf(Args) == 0) null else &input, create, dropObject) orelse return null;
            return .{ .lease = l, .item = @ptrCast(@alignCast(l.object)) };
        }
        pub fn release(b: Self) void {
            b.lease.release();
        }
        fn create(arg: ?*anyopaque, mem: *Memory) callconv(.c) ?*anyopaque {
            const params: Args = if (Args == void)
                {}
            else if (@sizeOf(Args) == 0)
                .{}
            else
                @as(*const Args, @ptrCast(@alignCast(arg.?))).*;
            const a = mem.allocator();
            const item = a.create(T) catch return null;
            item.* = T.init(mem, params) catch {
                a.destroy(item);
                return null;
            };
            return item;
        }
        fn shrinkObject(object: ?*anyopaque, mem: *Memory) callconv(.c) void {
            const item: *T = @ptrCast(@alignCast(object.?));
            item.shrink(mem);
        }
        fn dropObject(object: ?*anyopaque, mem: *Memory) callconv(.c) void {
            const item: *T = @ptrCast(@alignCast(object.?));
            if (@hasDecl(T, "deinit")) item.deinit(mem);
            mem.allocator().destroy(item);
        }
    };
}

pub const Buffer = struct {
    value: Value,
    bytes: []u8,
};

/// For pending jobs pass the scratch memory pointer separately through join.
/// Write the dedicated output before completion. Never pass the Call itself.
pub const Call = struct {
    raw: *CT,

    pub fn memory(c: Call) *Memory {
        return @ptrCast(c.raw.memory);
    }

    pub fn allocator(c: Call) std.mem.Allocator {
        return c.memory().allocator();
    }

    /// Borrow until release or the end of this synchronous call. See Instances.md.
    pub fn acquire(c: Call, spec: Instance, arg: ?*anyopaque, create: *const fn (?*anyopaque, *Memory) callconv(.c) ?*anyopaque, destroy: *const fn (?*anyopaque, *Memory) callconv(.c) void) ?Lease {
        var handle_ptr: ?*anyopaque = null;
        const token = c.raw.acquireInstance.?(c.raw, spec.provider, spec.kind, spec.key.ptr, spec.key.len, @backingInt(spec.mode), spec.hint_bytes, arg, @ptrCast(create), @ptrCast(destroy), if (spec.shrink) |f| @ptrCast(f) else null, &handle_ptr) orelse return null;
        return .{ .raw = c.raw, .token = token, .object = handle_ptr.? };
    }

    pub fn workspace(c: Call) Workspace {
        return .{ .call = c };
    }

    pub fn request(c: Call) Value {
        return c.raw.request;
    }

    pub fn state(c: Call) Value {
        return c.raw.state;
    }

    /// Retention policy only. It must never affect the result of a sample.
    pub fn accessHint(c: Call) AccessHint {
        return switch (c.raw.accessHint) {
            abi.CT_ACCESS_SEQUENCE => .sequence,
            abi.CT_ACCESS_PREDICTED => .predicted,
            else => .single,
        };
    }

    pub fn editor(c: Call) ?String {
        return c.raw.editor orelse return null;
    }

    pub fn kind(c: Call, value: Value) c_int {
        return c.raw.kind.?(value);
    }

    pub fn count(c: Call, value: Value) usize {
        return c.raw.count.?(value);
    }

    /// Object keys in UTF-8 lexicographic order.
    pub fn keyAt(c: Call, obj: Value, position: usize) ?String {
        return c.raw.key.?(obj, position) orelse return null;
    }

    pub fn at(c: Call, rows: Value, position: usize) Value {
        return c.raw.at.?(rows, position);
    }

    pub fn get(c: Call, obj: Value, key: String) Value {
        return c.raw.get.?(obj, key);
    }

    /// Find the current position. Use byKey for order-independent reads.
    pub fn index(c: Call, rows: Value, local: Value) ?usize {
        const position = abi.ct_index(c.raw, rows, local);
        if (position < 0) return null;
        return @intCast(position);
    }

    pub fn byKey(c: Call, rows: Value, key: String) Value {
        return c.raw.byKey.?(rows, key);
    }

    pub fn setByKey(c: Call, rows: Value, key: String, row: Value) void {
        c.raw.setByKey.?(c.raw, rows, key, row);
    }

    pub fn scalar(c: Call, value: Value) f64 {
        return c.raw.number.?(value);
    }

    pub fn text(c: Call, value: Value) ?String {
        return c.raw.text.?(value) orelse return null;
    }

    pub fn slice(c: Call, value: Value) ?[]const u8 {
        return std.mem.span(c.text(value) orelse return null);
    }

    pub fn data(c: Call, value: Value) ?[]const u8 {
        var length: usize = 0;
        const ptr: [*]const u8 = @ptrCast(c.raw.data.?(value, &length) orelse return null);
        return ptr[0..length];
    }

    pub fn number(c: Call, obj: Value, key: String) f64 {
        return c.raw.number.?(c.get(obj, key));
    }

    pub fn matches(c: Call, obj: Value, key: String, value: []const u8) bool {
        return equal(c.text(c.get(obj, key)) orelse return false, value);
    }

    /// Pass the cursor returned by raw.text. Only a matched /field/@key advances it.
    pub fn pathRow(c: Call, parent: Value, cursor: *[*c]const u8, field: String) Value {
        return abi.ct_path_row(c.raw, parent, cursor, field);
    }

    /// Wrap any plugin-defined position, without assuming time or media.
    pub fn locationHit(c: Call, position: Value) Value {
        return abi.ct_location_hit(c.raw, position);
    }

    pub fn locationMember(c: Call, collection: String, key: Value) Value {
        return abi.ct_location_member(c.raw, collection, key);
    }

    pub fn locationKey(c: Call, position: Value, collection: String) Value {
        return abi.ct_location_key(c.raw, position, collection);
    }

    /// Image pixels per interface point, for text and handles in an editor.
    pub fn scale(c: Call) f64 {
        return abi.ct_scale(c.raw);
    }

    pub fn num(c: Call, n: f64) Value {
        return c.raw.num.?(c.raw, n);
    }

    pub fn str(c: Call, s: String) Value {
        return c.raw.str.?(c.raw, s);
    }

    pub fn boolean(c: Call, b: bool) Value {
        return c.raw.boolean.?(c.raw, @intFromBool(b));
    }

    pub fn array(c: Call) Value {
        return c.raw.array.?(c.raw);
    }

    pub fn append(c: Call, rows: Value, value: Value) void {
        c.raw.append.?(c.raw, rows, value);
    }

    pub fn set(c: Call, rows: Value, position: usize, value: Value) void {
        c.raw.set.?(c.raw, rows, position, value);
    }

    pub fn object(c: Call) Value {
        return c.raw.object.?(c.raw);
    }

    pub fn clone(c: Call, value: Value) Value {
        return c.raw.clone.?(c.raw, value);
    }

    pub fn put(c: Call, obj: Value, key: String, value: Value) void {
        c.raw.put.?(c.raw, obj, key, value);
    }

    pub fn putNumber(c: Call, obj: Value, key: String, n: f64) bool {
        const value = c.raw.num.?(c.raw, n) orelse return false;
        c.put(obj, key, value);
        return true;
    }

    pub fn putBool(c: Call, obj: Value, key: String, enabled: bool) bool {
        c.put(obj, key, c.boolean(enabled) orelse return false);
        return true;
    }

    pub fn putText(c: Call, obj: Value, key: String, s: String) bool {
        c.put(obj, key, c.str(s) orelse return false);
        return true;
    }

    pub fn buffer(c: Call, length: usize) ?Buffer {
        var address: ?*anyopaque = null;
        const value = c.raw.buffer.?(c.raw, length, &address) orelse return null;
        const bytes: [*]u8 = @ptrCast(address orelse return null);
        return .{ .value = value, .bytes = bytes[0..length] };
    }

    /// Read the single upstream projection. Null forwards the current request.
    pub fn read(c: Call, id: u64, query: Value) Value {
        return c.raw.read.?(c.raw, id, query);
    }

    pub fn preview(c: Call) Value {
        return c.raw.preview.?(c.raw);
    }

    pub fn format(c: Call, id: u64) ?String {
        return c.raw.format.?(c.raw, id) orelse return null;
    }

    pub fn selectKeys(c: Call, path: String, query: Value) Value {
        return c.raw.selectKeys.?(c.raw, path, query);
    }

    pub fn catalog(c: Call, id: u64, collection: String) Value {
        return c.raw.catalog.?(c.raw, id, collection);
    }

    pub fn catalogQuery(c: Call, id: u64, collection: String, query: Value) Value {
        return c.raw.catalogQuery.?(c.raw, id, collection, query);
    }

    pub fn assetDigest(c: Call, id: u64) ?String {
        return c.raw.assetDigest.?(c.raw, id) orelse return null;
    }

    pub fn fileDigest(c: Call, package: ?String, path: String) ?String {
        return c.raw.fileDigest.?(c.raw, package, path) orelse return null;
    }

    pub fn asset(c: Call, id: u64) Value {
        return c.raw.asset.?(c.raw, id);
    }

    pub fn store(c: Call, title: String, bytes: Value) u64 {
        return c.raw.store.?(c.raw, title, bytes);
    }

    pub fn file(c: Call, package: ?String, path: String) ?String {
        return c.raw.file.?(c.raw, package, path) orelse return null;
    }

    pub fn symbol(c: Call, package: String, entry: String) ?*anyopaque {
        return c.raw.symbol.?(c.raw, package, entry);
    }

    /// Check this call without changing job progress. Workers use CTCompletion.
    pub fn cancelled(c: Call) bool {
        return c.raw.cancelled.?(c.raw) != 0;
    }

    /// False means cancelled.
    pub fn progress(c: Call, fraction: f64, message: String) bool {
        return c.raw.progress.?(c.raw, fraction, message) != 0;
    }

    pub fn fail(c: Call, message: String) Value {
        return c.raw.fail.?(c.raw, message);
    }

    pub fn pending(
        c: Call,
        result: Value,
        job: ?*anyopaque,
        start: *const fn (?*anyopaque, Completion) callconv(.c) void,
        join: *const fn (?*anyopaque) callconv(.c) void,
    ) Value {
        return c.raw.pending.?(c.raw, result, job, start, join);
    }

    pub const ResourceCallback = *const fn (?*anyopaque) callconv(.c) void;

    pub fn resource(c: Call, name: String, pointer: ?*anyopaque, cost: usize, release: ResourceCallback, wait: ?ResourceCallback) Value {
        return c.raw.resource.?(c.raw, name, pointer, cost, release, wait);
    }

    /// A CPU consumer waits for the resource before using its handle.
    pub fn handle(c: Call, value: Value, name: String) ?*anyopaque {
        return c.raw.handle.?(c.raw, value, name);
    }

    pub fn deviceHandle(c: Call, value: Value, name: String) ?*anyopaque {
        return c.raw.deviceHandle.?(c.raw, value, name);
    }

    pub fn ephemeral(c: Call) void {
        c.raw.ephemeral.?(c.raw);
    }

    pub fn cacheAvailable(c: Call) usize {
        return c.raw.cacheAvailable.?(c.raw);
    }

    /// A borrowed byte value. Only inspect found on a hit.
    pub fn restore(c: Call, key: String, frame: u64, found: *u64) Value {
        return c.raw.restore.?(c.raw, key, frame, found);
    }

    pub fn checkpoint(c: Call, key: String, frame: u64, bytes: Value) bool {
        return c.raw.checkpoint.?(c.raw, key, frame, bytes) != 0;
    }

    /// "light" or "dark" in ct_draw, null otherwise.
    pub fn appearance(c: Call) Value {
        return c.raw.appearance.?(c.raw);
    }
};
