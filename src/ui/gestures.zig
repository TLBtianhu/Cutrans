//! One press captures its field and revision. All controls share the same commit and cancellation rules.
const std = @import("std");
const ui = @import("nanoui").ui;
const inspector = @import("panel.zig");
const Panel = inspector.Panel;
const bindings = @import("bindings.zig");
const Field = bindings.Field;
const Ctx = ui.Context;
const Str = bindings.Str;

const Mode = enum { idle, armed, drag, text, press, menu };
pub const Gesture = struct {
    id: u64 = 0,
    revision: u64 = 0,
    field: Field = undefined,
    mode: Mode = .idle,
    last_x: f32 = 0,
    last_y: f32 = 0,
    keys: []const Str = &.{},
    menu_index: usize = 0,
    menu_revision: u64 = 0,
    filtered: std.ArrayList(usize) = .empty,
    reveal_option: bool = false,
    displacement: f64 = 0,
    delta: f64 = 0,
    seen: bool = false,
};

pub fn cancelControl(self: *Panel) void {
    self.gesture = .{};
    self.just_submitted = null;
    self.action_id = 0;
    self.problem = null;
    self.event = .cancel;
}

pub fn invalidate(self: *Panel, reason: Str) void {
    cancelControl(self);
    self.problem = reason;
}

pub fn start(self: *Panel, c: *Ctx, id: u64, f: Field, revision: u64, mode: Mode) !void {
    _ = self.arena.reset(.retain_capacity);
    self.gesture = .{
        .mode = mode,
        .id = id,
        .revision = revision,
        .field = try f.snapshot(self.arena.allocator()),
        .last_x = c.input.mouse.x,
        .last_y = c.input.mouse.y,
        .seen = true,
    };
    self.problem = null;
}

pub fn finish(self: *Panel, c: *Ctx, edit: bindings.Edit) !void {
    const g = self.gesture;
    const patches = try g.field.patches(c.alloc(), edit);
    if (patches.array.items.len > 0) {
        if (g.mode == .text) self.just_submitted = g;
        self.event = .{ .commit = .{ .revision = g.revision, .patches = patches } };
    } else if (g.mode == .drag) self.event = .cancel;
    self.gesture = .{};
    self.problem = null;
    c.changed = true;
}

/// UI ids track field names, options and object keys across reordering.
/// Also check the actual targets before reusing an in-flight gesture.
pub fn owns(self: *Panel, id: u64, f: Field) bool {
    const g = &self.gesture;
    if (g.mode == .idle or g.id != id) return false;
    if (g.field.kind != f.kind or !std.mem.eql(u8, g.field.target, f.target) or g.field.local_issue != f.local_issue or g.field.targets.len != f.targets.len) return false;
    for (g.field.targets, f.targets) |a, b| if (!std.mem.eql(u8, a.path, b.path)) return false;
    g.seen = true;
    return true;
}

pub fn press(self: *Panel, c: *Ctx, f: Field, rev: u64, it: ui.Interaction) !bool {
    if (it.pressed and c.input.pressed) try start(self, c, it.id, f, rev, .press);
    if (it.clicked and !c.input.released) try start(self, c, it.id, f, rev, .press);
    if (!owns(self, it.id, f)) return false;
    if (it.clicked) return true;
    if (!c.input.down) cancelControl(self);
    return false;
}
