//! One token per successful acquisition, even when the object is shared.
//! Only the invocation that received a token can return it.
const std = @import("std");
const instances = @import("../instances.zig");
const S = []const u8;

/// The package whose declarations apply may be linked into another package's
/// native image. A symbol enters a new image, a static link stays in this one.
/// All names borrow immutable installed manifests for the duration of the call.
pub const Selection = struct { format: S, entry: S, package: S };

pub const Scope = struct {
    selected: ?Selection = null,
    registry: *anyopaque,
    caller: S,
    image: S,
    // Only service snapshots may resolve symbols concurrently. Never hold
    // this lock across plugin execution, an instance lease, or a linked call.
    load_lock: ?*std.c.pthread_mutex_t = null,
    lookup: ?*const fn (Scope, ?S) ?Provider = null,
    link: ?*const fn (Scope, S) anyerror!Scope = null,
    symbol: ?*const fn (Scope, S, S) anyerror!Symbol = null,

    pub fn provider(self: Scope, name: ?S) ?Provider {
        const resolve = self.lookup orelse return null;
        return resolve(self, name);
    }

    pub fn linked(self: Scope, name: S) !Scope {
        const resolve = self.link orelse return error.UnsupportedPluginCallback;
        return resolve(self, name);
    }

    pub fn imported(self: Scope, name: S, entry: S) !Symbol {
        const resolve = self.symbol orelse return error.UnsupportedPluginCallback;
        if (self.load_lock) |lock| _ = std.c.pthread_mutex_lock(lock);
        defer if (self.load_lock) |lock| {
            _ = std.c.pthread_mutex_unlock(lock);
        };
        return resolve(self, name, entry);
    }
};

pub const Symbol = struct {
    address: *const anyopaque,
    scope: Scope,
};

pub const Provider = struct {
    name: S,
    digest: [64]u8,
    /// Receipt digests of this provider and its resolved static dependencies.
    /// Borrowed from the registry for acquisition only.
    packages: []const [64]u8 = &.{},
    pin: instances.Pin,
};

const Borrow = struct {
    token: *anyopaque,
    lease: instances.Lease,
};

// An opaque number avoids reusing the address of an arena slot from an
// earlier call. Never interpret a token supplied by a plugin as a pointer.
var sequence: std.atomic.Value(usize) = .init(1);

pub const Leases = struct {
    active: std.ArrayList(Borrow) = .empty,

    pub fn add(self: *Leases, temp: std.mem.Allocator, lease: instances.Lease) ?*anyopaque {
        var id = sequence.fetchAdd(1, .monotonic);
        if (id == 0) id = sequence.fetchAdd(1, .monotonic);
        const token: *anyopaque = @ptrFromInt(id);
        self.active.append(temp, .{ .token = token, .lease = lease }) catch {
            lease.release();
            return null;
        };
        return token;
    }

    pub fn release(self: *Leases, token: *anyopaque) void {
        var i = self.active.items.len;
        while (i > 0) {
            i -= 1;
            if (self.active.items[i].token != token) continue;
            const item = self.active.orderedRemove(i);
            item.lease.release();
            return;
        }
    }

    pub fn releaseAll(self: *Leases) void {
        while (self.active.pop()) |item| item.lease.release();
    }
};
