//! A shared view and the connection acting on it have distinct identities.
const j = @import("../values.zig");
const V = j.V;
const S = j.S;
const A = j.A;
const eq = j.eq;

pub const Slot = struct {
    space: S,
    observer: S,
    view_id: S,
    client: S = "",
    shared: bool = false,
    // Identity of the current caller is independent of the shared settings.
    actor: S = "",

    pub fn parse(args: V) !Slot {
        const shared = j.get(args, "_shared") orelse V{ .bool = false };
        if (shared == .bool and shared.bool) return parseShared(args);
        const client = try j.optionalString(args, "_client");
        return .{ .space = try j.str(args, "space"), .observer = try j.optionalString(args, "observer"), .view_id = try j.optionalString(args, "viewId"), .client = client, .actor = client };
    }
    pub fn parseShared(args: V) !Slot {
        return .{ .space = try j.str(args, "space"), .observer = try j.optionalString(args, "observer"), .view_id = try j.optionalString(args, "viewId"), .shared = true, .actor = try j.optionalString(args, "_client") };
    }
    pub fn matches(self: Slot, other: Slot) bool {
        return self.shared == other.shared and eq(self.space, other.space) and eq(self.observer, other.observer) and eq(self.view_id, other.view_id) and eq(self.client, other.client);
    }
    pub fn clone(self: Slot, a: A) !Slot {
        return .{
            .space = try a.dupe(u8, self.space),
            .observer = try a.dupe(u8, self.observer),
            .view_id = try a.dupe(u8, self.view_id),
            .client = try a.dupe(u8, self.client),
            .shared = self.shared,
            .actor = try a.dupe(u8, self.actor),
        };
    }
};
