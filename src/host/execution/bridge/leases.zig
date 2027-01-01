//! One token per successful acquisition, even when the object is shared.
//! Only the invocation that received a token can return it.
const std = @import("std");
const instances = @import("../instances.zig");
const S = []const u8;

pub const Scope = struct {
    registry: *const anyopaque,
    caller: S,
    lookup: *const fn (*const anyopaque, S, ?S) ?Provider,

    pub fn provider(self: Scope, name: ?S) ?Provider {
        return self.lookup(self.registry, self.caller, name);
    }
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
