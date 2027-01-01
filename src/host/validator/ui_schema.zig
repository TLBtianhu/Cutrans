//! Validate the layout against the same logical schema used by the other
//! writers. A layout only describes bindings, never additional logical values.
const std = @import("std");
const schema = @import("schema.zig");
const j = @import("values.zig");
const A = j.A;
const V = j.V;
const S = j.S;
const eq = j.eq;

const Kind = enum { column, row, group, field, list, action, canvas };
const Control = enum { auto, number, slider, knob, toggle, segments, menu, text };

fn checkKeys(a: A, node: V, allowed: []const S, path: S, location: *S) !void {
    keys: for (node.object.keys()) |key| {
        if (eq(key, "kind") or eq(key, "when")) continue;
        for (allowed) |name| if (eq(key, name)) continue :keys;
        location.* = try a.print("{s}.{s}", .{ path, key });
        return error.UnknownUiProperty;
    }
}

// The selected row is resolved against live values at the start of a gesture.
// At installation we can check the identity boundary and the item's schema.
fn resolve(logic: V, path: S) !V {
    if (path.len < 2 or path[0] != '/') return error.InvalidUiPath;
    var node = logic;
    var parts = std.mem.splitScalar(u8, path[1..], '/');
    while (parts.next()) |part| {
        if (part.len == 0) return error.InvalidUiPath;
        if (eq(try j.str(node, "type"), "array")) {
            const identity = if (j.get(node, "identity")) |id| id.bool else false;
            if (part[0] == '@') {
                if (!identity or part.len > 65) return error.InvalidUiRow;
                for (part[1..]) |ch| if (!std.ascii.isAlphanumeric(ch) and ch != '-' and ch != '_') return error.InvalidUiRow;
            } else {
                if (identity or (part.len > 1 and part[0] == '0')) return error.InvalidUiRow;
                for (part) |ch| if (!std.ascii.isDigit(ch)) return error.InvalidUiRow;
                const index = std.fmt.parseUnsigned(u64, part, 10) catch return error.InvalidUiRow;
                if (j.get(node, "maxItems")) |max| if (index >= try j.number(max)) return error.InvalidUiRow;
            }
            node = try j.field(node, "items");
        } else {
            node = j.get(j.get(node, "fields") orelse return error.InvalidUiPath, part) orelse return error.UnknownUiField;
        }
    }
    return node;
}

fn controlFor(field: V, control: Control) !void {
    const t = try j.str(field, "type");
    const numeric = eq(t, "integer") or eq(t, "number");
    const choices = j.get(field, "enum") != null;
    const keyed = if (j.get(field, "identity")) |identity| identity.bool else false;
    const ok = switch (control) {
        .auto => !eq(t, "object") and !keyed,
        .number => numeric,
        .slider, .knob => blk: {
            if (numeric and (j.get(field, "min") == null or j.get(field, "max") == null)) return error.UiControlNeedsBounds;
            break :blk numeric;
        },
        .toggle => eq(t, "boolean"),
        .segments => eq(t, "string") and choices,
        .menu => (eq(t, "string") and choices) or eq(t, "local") or eq(t, "resource"),
        .text => eq(t, "string") and !choices,
    };
    if (!ok) return error.UiControlTypeMismatch;
}

const Layout = struct {
    a: A,
    manifest: V,
    logic: V,
    location: *S,

    /// Hiding a control never changes what it holds. The rule names one
    /// choice field and the values that make this part of the panel relevant.
    fn condition(self: Layout, rule: V) !void {
        if (rule != .object or rule.object.count() != 2) return error.InvalidUiCondition;
        const field = try resolve(self.logic, try j.str(rule, "path"));
        const wanted = try j.list(try j.field(rule, "is"));
        if (wanted.len == 0) return error.InvalidUiCondition;
        const t = try j.str(field, "type");
        for (wanted) |value| {
            if (eq(t, "boolean")) {
                if (value != .bool) return error.InvalidUiCondition;
                continue;
            }
            const options = j.get(field, "enum") orelse return error.InvalidUiCondition;
            const text = try j.text(value);
            for (options.array.items) |option| {
                if (eq(option.string, text)) break;
            } else return error.InvalidUiCondition;
        }
    }

    fn visit(self: Layout, node: V, path: S, depth: usize) anyerror!void {
        const at = self.location;
        const a = self.a;
        at.* = path;
        if (depth > 256) return error.UiTooDeep;
        if (node != .object) return error.ExpectedUiNode;
        at.* = try a.print("{s}.kind", .{path});
        const kind = std.meta.stringToEnum(Kind, try j.str(node, "kind")) orelse return error.UnknownUiKind;
        if (j.get(node, "when")) |rule| {
            at.* = try a.print("{s}.when", .{path});
            try self.condition(rule);
        }
        switch (kind) {
            .column, .row, .group => {
                if (kind == .group) {
                    try checkKeys(a, node, &.{ "children", "title", "collapsed" }, path, at);
                    at.* = try a.print("{s}.title", .{path});
                    if (std.mem.trim(u8, try j.str(node, "title"), &std.ascii.whitespace).len == 0) return error.EmptyTitle;
                    at.* = try a.print("{s}.collapsed", .{path});
                    if (j.get(node, "collapsed")) |value| if (value != .bool) return error.ExpectedBoolean;
                } else try checkKeys(a, node, &.{"children"}, path, at);
                at.* = try a.print("{s}.children", .{path});
                const children = try j.list(try j.field(node, "children"));
                if (children.len == 0) return error.EmptyUiChildren;
                for (children, 0..) |child, i| {
                    try self.visit(child, try a.print("{s}.children[{d}]", .{ path, i }), depth + 1);
                }
            },
            .field, .list => {
                try checkKeys(a, node, if (kind == .list) &.{"path"} else &.{ "path", "control" }, path, at);
                at.* = try a.print("{s}.path", .{path});
                const binding = try j.str(node, "path");
                at.* = try a.print("{s}.path ({s})", .{ path, binding });
                const field = try resolve(self.logic, binding);
                if (kind == .list) {
                    if (!eq(try j.str(field, "type"), "array") or !(j.get(field, "identity") orelse return error.UiListNeedsIdentity).bool)
                        return error.UiListNeedsIdentity;
                    return;
                }
                at.* = try a.print("{s}.control ({s})", .{ path, binding });
                const name = if (j.get(node, "control")) |value| try j.text(value) else "auto";
                at.* = try a.print("{s}.control ({s}, {s})", .{ path, binding, name });
                const control = std.meta.stringToEnum(Control, name) orelse return error.UnknownUiControl;
                try controlFor(field, control);
            },
            .action => {
                try checkKeys(a, node, &.{ "name", "args" }, path, at);
                at.* = try a.print("{s}.name", .{path});
                const name = try j.str(node, "name");
                at.* = try a.print("{s}.name ({s})", .{ path, name });
                const action = j.get(j.get(self.manifest, "actions") orelse return error.UnknownAction, name) orelse return error.UnknownAction;
                at.* = try a.print("{s}.args ({s})", .{ path, name });
                const args = try j.field(action, "args");
                // An omitted object opens the form. An explicit object is a
                // fixed call and must be usable without filling in the form.
                const supplied = j.get(node, "args") orelse return;
                if (supplied != .object) return error.ExpectedObject;
                if (j.get(action, "capability") != null) return error.CapabilityNeedsForm;
                _ = try schema.fill(a, args, supplied, false);
            },
            .canvas => {
                try checkKeys(a, node, &.{ "editor", "height", "slot", "path" }, path, at);
                at.* = try a.print("{s}.height", .{path});
                const height = j.number(try j.field(node, "height")) catch return error.InvalidCanvasHeight;
                if (height < 48 or height > 1024) return error.InvalidCanvasHeight;
                // A slot names an editing role. The containing package never
                // imports an independent editor just to place it here.
                if (j.get(node, "slot")) |slot| {
                    at.* = try a.print("{s}.slot", .{path});
                    if (j.get(node, "editor") != null or !schema.formatName(try j.text(slot)))
                        return error.InvalidCanvasSlot;
                    if (j.get(node, "path")) |binding| {
                        at.* = try a.print("{s}.path", .{path});
                        const ref = try resolve(self.logic, try j.text(binding));
                        if (try schema.kind(ref) != .ref) return error.InvalidCanvasTarget;
                    }
                    return;
                }
                if (j.get(node, "path") != null) {
                    at.* = try a.print("{s}.path", .{path});
                    return error.InvalidCanvasTarget;
                }
                at.* = try a.print("{s}.editor", .{path});
                const full = try j.str(node, "editor");
                at.* = try a.print("{s}.editor ({s})", .{ path, full });
                const name = try j.str(self.manifest, "name");
                const slash = std.mem.findScalar(u8, full, '/') orelse return error.InvalidCanvasEditor;
                if (!eq(name, full[0..slash])) return error.InvalidCanvasEditor;
                const editors = j.get(self.manifest, "editors") orelse return error.InvalidCanvasEditor;
                const editor = j.get(editors, full[slash + 1 ..]) orelse return error.InvalidCanvasEditor;
                if (!eq(try j.str(editor, "target"), name)) return error.InvalidCanvasEditor;
            },
        }
    }
};

pub fn check(a: A, manifest: V, location: *S) !void {
    const root = j.get(manifest, "ui") orelse return;
    location.* = "ui";
    const logic = j.get(manifest, "schema") orelse return error.MissingSchema;
    var scratch = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer scratch.deinit();
    var path: S = "ui";
    const layout = Layout{ .a = scratch.allocator(), .manifest = manifest, .logic = logic, .location = &path };
    layout.visit(root, "ui", 0) catch |err| {
        const detail: S = switch (err) {
            error.UnknownUiField, error.InvalidUiPath => "路径须指向逻辑 Schema 内的字段",
            error.InvalidUiRow => "带 identity 的列表须用 @ 或 @行键，普通数组用下标",
            error.UiListNeedsIdentity => "list 须绑定带 identity 的对象数组",
            error.UiControlNeedsBounds => "滑杆和旋钮需要字段同时声明 min 和 max",
            error.UiControlTypeMismatch => "控件与字段类型不匹配",
            error.UnknownUiControl => "未知控件",
            error.UnknownAction => "请引用 actions 中已有的动作",
            error.CapabilityNeedsForm => "此动作需要选择实现，请省略布局节点的 args 以打开表单",
            error.InvalidCanvasEditor => "画布须引用本包声明并指向当前合成的 包名/键",
            error.InvalidCanvasSlot => "slot 应写有效的角色名，不能同时指定 editor",
            error.InvalidCanvasTarget => "只有 slot 画布可写 path，且路径须指向 ref 字段",
            error.InvalidCanvasHeight => "画布高度须为 48 到 1024 的整数",
            error.EmptyUiChildren => "布局至少需要一个子节点",
            error.UnknownUiKind => "未知布局节点",
            error.InvalidUiCondition => "when 须写 path 和 is，path 指向选项或开关字段，is 列出它的取值",
            error.UnknownUiProperty => "此节点没有该属性",
            else => "",
        };
        location.* = if (detail.len == 0) try a.dupe(u8, path) else try a.print("{s}，{s}", .{ path, detail });
        return err;
    };
}
