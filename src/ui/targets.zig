//! Script and accessibility identities for the inspector. Use resolved schema
//! paths, not layout positions, translated titles or transient NanoUI node ids.
const std = @import("std");
const ui = @import("nanoui").ui;
const bindings = @import("bindings.zig");
const Str = bindings.Str;
const Ctx = ui.Context;
const Target = ui.access.Target;

pub const Scope = struct {
    prefix: Str = "",
    name: Str = "inspector",

    pub fn init(view: bool) Scope {
        return if (view) .{ .prefix = "view/", .name = "view" } else .{};
    }

    pub fn argument(s: Scope, c: *Ctx, name: Str) Scope {
        return .{ .prefix = c.print("{s}argument/{s}/", .{ s.prefix, name }), .name = "argument" };
    }

    fn target(s: Scope, id: Str, action: Str) Target {
        return .{ .id = id, .scope = s.name, .action = action };
    }

    pub fn toolbar(s: Scope, c: *Ctx, action: Str) Target {
        return s.target(c.print("{s}inspector/{s}", .{ s.prefix, action }), action);
    }

    pub fn command(s: Scope, c: *Ctx, action: Str, name: Str) Target {
        return s.target(c.print("{s}{s}/{s}", .{ s.prefix, action, name }), action);
    }

    pub fn list(s: Scope, c: *Ctx, path: Str, action: Str) Target {
        return s.target(c.print("{s}list/{s}{s}", .{ s.prefix, action, path }), action);
    }

    pub fn row(s: Scope, c: *Ctx, path: Str, key: Str) Target {
        return s.target(c.print("{s}row{s}/@{s}", .{ s.prefix, path, key }), "select");
    }
};

fn ascending(_: void, a: Str, b: Str) bool {
    return std.mem.lessThan(u8, a, b);
}

// A multi-edit is identified by the complete set, independent of the order
// the user selected rows. Keep patch generation in the original order.
fn paths(a: std.mem.Allocator, f: bindings.Field) !Str {
    if (f.targets.len < 2) return f.path;
    const sorted = try a.alloc(Str, f.targets.len);
    for (f.targets, sorted) |t, *path| path.* = t.path;
    std.mem.sort(Str, sorted, {}, ascending);
    return std.mem.join(a, ",", sorted);
}

fn encode(a: std.mem.Allocator, key: Str) !Str {
    var out: std.ArrayList(u8) = .empty;
    const hex = "0123456789ABCDEF";
    for (key) |ch| {
        if (std.ascii.isAlphanumeric(ch) or std.mem.indexOfScalar(u8, "._~-", ch) != null) {
            try out.append(a, ch);
        } else {
            try out.appendSlice(a, &.{ '%', hex[ch >> 4], hex[ch & 15] });
        }
    }
    return out.items;
}

pub const Field = struct {
    scope: Scope,
    path: Str,

    pub fn init(c: *Ctx, scope: Scope, f: bindings.Field) !Field {
        return .{ .scope = scope, .path = try paths(c.alloc(), f) };
    }

    pub fn reset(f: Field, c: *Ctx) Target {
        return f.scope.target(c.print("{s}reset{s}", .{ f.scope.prefix, f.path }), "reset");
    }

    pub fn open(f: Field, c: *Ctx) Target {
        return f.scope.target(c.print("{s}source{s}", .{ f.scope.prefix, f.path }), "openSource");
    }

    pub fn import(f: Field, c: *Ctx) Target {
        return f.scope.target(c.print("{s}import{s}", .{ f.scope.prefix, f.path }), "importFile");
    }

    pub fn filter(f: Field, c: *Ctx) Target {
        return f.scope.target(c.print("{s}filter{s}", .{ f.scope.prefix, f.path }), "filter");
    }

    // A dependent choice like /cue/stand can point to different lists
    // containing the same keys. Include its resolved source while open.
    pub fn option(f: Field, c: *Ctx, source: Str, value: Str) !Target {
        const dynamic = std.mem.startsWith(u8, source, "#") or std.mem.indexOf(u8, source, "/@") != null;
        const suffix = if (dynamic) c.print(":{s}", .{source}) else "";
        return f.scope.target(c.print("{s}option{s}{s}/{s}", .{ f.scope.prefix, f.path, suffix, try encode(c.alloc(), value) }), "choose");
    }

    // The closed field and its active text editor have the same identity.
    // Targets assigned here contain only frame-owned or static strings.
    pub fn bind(f: Field, c: *Ctx, start: usize) !void {
        for (c.a11y_items.items[start..]) |*item| {
            if (item.target != null) continue;
            const action: Str = switch (item.role) {
                .slider, .text_field => "edit",
                .switch_toggle => "toggle",
                .menu_button => "open",
                .radio_button => {
                    // The label is a title for people. The stored choice is the value.
                    item.target = try f.option(c, "", item.value);
                    continue;
                },
                else => continue,
            };
            item.target = f.scope.target(c.print("{s}field{s}", .{ f.scope.prefix, f.path }), action);
        }
    }
};
