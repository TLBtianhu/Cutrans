//! The fields of a view have their own schema and selection. A change is
//! validated by view(), never by a document patch, action or history write.
const std = @import("std");
const host = @import("session");
const j = host.j;
const ui = @import("nanoui").ui;
const inspector = @import("inspector");
const ctl = @import("../controls.zig");
const Binding = @import("inspector_canvas.zig").Binding;
const Arena = std.heap.ArenaAllocator;

fn actionSchema(raw: *anyopaque, a: std.mem.Allocator, action: j.V, args: j.V) !inspector.bindings.ActionSchema {
    const lookup: *const host.choices.Lookup = @ptrCast(@alignCast(raw));
    const schema = try host.capabilities.expand(a, lookup.modules, action, args);
    const provider = j.str(args, "provider") catch "";
    return .{ .schema = schema, .provider_digest = lookup.modules.digest(provider) orelse "" };
}

/// Inspector fields and monitor tools resolve local references against the
/// same composition. The lookup and its snapshot outlive this layout pass.
pub fn localSource(lookup: *host.choices.Lookup, manifest: j.V, comp: j.V) !inspector.bindings.Logic {
    return .{
        .schema = try j.field(manifest, "schema"),
        .values = try j.field(comp, "values"),
        .index = if (lookup.pinned) |snapshot| inspector.bindings.Index.borrow(snapshot.rowIndexById(lookup.id)) else null,
        .connections = .{
            .ptr = lookup,
            .actionSchema = actionSchema,
            .entries = host.choices.Lookup.entries,
            .local = host.choices.Lookup.local,
            .watchLocal = host.choices.Lookup.watchLocal,
            .watch = host.choices.Lookup.watch,
            .route = host.choices.Lookup.route,
            .newRow = host.choices.newRow,
            .decoration = host.choices.Lookup.decoration,
            .constraint = host.constraint,
        },
    };
}

pub const Selection = struct {
    owned: Arena = .init(std.heap.page_allocator),
    value: inspector.Selection = .{},
    // Window-local change marker. A large, idle selection should not require
    // revisiting every key at the playback frame rate.
    generation: u64 = 0,

    pub fn deinit(self: *Selection) void {
        self.owned.deinit();
        self.* = .{ .generation = self.generation +% 1 };
    }

    pub fn set(self: *Selection, next: inspector.Selection) !void {
        // Shift-click borrows keys from both the previous selection and the
        // current frame. Copy them before dropping the previous selection.
        var copy: Selection = .{};
        errdefer copy.deinit();
        const a = copy.owned.allocator();
        const keys = try a.alloc(j.S, next.keys.len);
        for (keys, next.keys) |*out, key| out.* = try a.dupe(u8, key);
        copy.value = .{ .path = try a.dupe(u8, next.path), .keys = keys };
        self.deinit();
        copy.generation = self.generation;
        self.* = copy;
    }
};

fn displayRows(node: j.V) usize {
    const fields = j.get(node, "fields") orelse return 1;
    var count: usize = 0;
    for (fields.object.values()) |child| count += displayRows(child);
    return count;
}

pub const Settings = struct {
    open: bool = false,
    selection: Selection = .{},

    pub fn reset(self: *Settings) void {
        self.open = false;
        self.selection.deinit();
    }

    pub fn toggle(self: *Settings, c: *ui.Context) bool {
        const it = ctl.disclosure(c, "视图参数", "", .button, self.open, ctl.target("inspector", "settings"));
        if (it.clicked) {
            self.open = !self.open;
            c.changed = true;
        }
        return it.clicked;
    }

    pub fn show(self: *Settings, c: *ui.Context, panel: *inspector.Panel, canvas: Binding, schema: j.V, source: inspector.bindings.Logic, height: f32) !void {
        const a = c.alloc();
        const settings = try canvas.view(a, null);
        const count = displayRows(schema);
        const natural_height: f32 = 72 + 41 * @as(f32, @floatFromInt(count));
        const area = ui.div(c).wFull().h(@min(natural_height, @max(105, height / 2))).clip();
        defer area.end();
        const event = panel.show(c, .{
            .id = canvas.args.editor.?,
            .title = "当前窗口",
            .icon = "eye",
            .schema = schema,
            .logic = settings,
            .local_source = source,
            .revision = @intCast(canvas.args.revision),
            .selection = self.selection.value,
        }) catch |err| {
            if (err != error.MissingTarget or self.selection.value.keys.len == 0) return err;
            self.selection.deinit();
            c.changed = true;
            return;
        };
        switch (event) {
            .select => |selection| try self.selection.set(selection),
            .commit => |change| {
                const next = try host.patchValues(a, settings, change.patches);
                _ = try canvas.view(a, next);
            },
            .none, .cancel, .preview => {},
            .action, .undo, .redo, .import, .open, .stage => return error.UnexpectedViewCommand,
        }
    }
};
