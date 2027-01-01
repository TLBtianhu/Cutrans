//! A composition can be edited through its declared controls, the complete
//! inspector, or an independently installed editor targeting its schema.
const std = @import("std");
const ui = @import("nanoui").ui;
const kit = @import("nanoui").kit;
const ctl = @import("../controls.zig");
const host = @import("session");
const j = host.j;

pub const Picker = struct {
    automatic: bool = false,
    standalone: ?j.S = null,
    opened: bool = false,
    selected: std.heap.ArenaAllocator = .init(std.heap.page_allocator),

    pub fn deinit(self: *Picker) void {
        self.selected.deinit();
    }

    pub fn spec(set: *const host.Modules, key: j.S) ?j.V {
        const index = std.mem.findScalar(u8, key, '/') orelse return null;
        if (!set.enabled(key[0..index])) return null;
        const pkg = set.manifest(key[0..index]) orelse return null;
        const editors = j.get(pkg, "editors") orelse return null;
        return j.get(editors, key[index + 1 ..]);
    }

    pub fn title(set: *const host.Modules, key: j.S) j.S {
        return j.str(spec(set, key) orelse return key, "title") catch key;
    }

    // Uninstalling a third-party editor does not change the work revision.
    pub fn removed(self: *Picker, set: *const host.Modules, target: j.S) bool {
        const key = self.standalone orelse return false;
        if (spec(set, key)) |declaration| {
            if (j.eq(j.str(declaration, "target") catch "", target) and !(j.get(declaration, "embeddedOnly") orelse j.V{ .bool = false }).bool) return false;
        }
        self.standalone = null;
        return true;
    }

    pub fn show(self: *Picker, c: *ui.Context, modules: *host.Modules, target: j.S, declared: bool) !bool {
        const selected = if (self.standalone) |name| try c.alloc().dupe(u8, name) else "";
        const it = ctl.disclosure(c, "编辑器", selected, .menu_button, self.opened, ctl.target("inspector", "editor"));
        if (it.clicked) {
            self.opened = !self.opened;
            c.changed = true;
        }
        if (!self.opened) return false;

        const a = c.alloc();
        const editors = try j.list(try modules.selectEditors(a, target, .standalone));
        var list: std.ArrayList(kit.MenuItem) = .empty;
        if (declared) try list.append(a, .{ .label = "插件布局", .checked = self.standalone == null and !self.automatic });
        try list.append(a, .{ .label = "通用检查器", .checked = self.standalone == null and (self.automatic or !declared) });
        if (editors.len > 0) try list.append(a, .{ .separator = true });
        for (editors) |editor| {
            const key = try j.text(editor);
            try list.append(a, .{
                .label = title(modules, key),
                .shortcut = key,
                .id = key,
                .checked = j.eq(self.standalone orelse "", key),
            });
        }
        const index = kit.menu(c, "inspectors", &self.opened, it.rect, list.items, .{
            .width = @min(290, c.size.w - 24),
            .placement = .bottom_end,
        }) orelse return false;
        const key = list.items[index].id;
        const automatic = key.len == 0 and index == @intFromBool(declared);
        if (self.automatic == automatic and j.eq(self.standalone orelse "", key)) return false;
        _ = self.selected.reset(.retain_capacity);
        self.standalone = if (key.len > 0) try self.selected.allocator().dupe(u8, key) else null;
        self.automatic = automatic;
        return true;
    }
};
