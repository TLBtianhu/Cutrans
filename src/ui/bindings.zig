//! Runtime controls for a validated schema and its normalized logic.
//! The panel borrows strings from that frame. Capture a field with snapshot()
//! together with the core's revision on press. Only submit patches on release.
//! Allocations belong to the caller's frame, gesture or command arena.
const std = @import("std");
const Allocator = std.mem.Allocator;
pub const Str = []const u8;
pub const Value = std.json.Value;

const binding_paths = @import("binding_paths.zig");
const Scope = binding_paths.Scope;
const eq = binding_paths.eq;
const get = binding_paths.get;
const text = binding_paths.text;
const identity = binding_paths.identity;
const rowKey = binding_paths.rowKey;
const checkKey = binding_paths.checkKey;

pub const Index = binding_paths.Index;
pub const Target = binding_paths.Target;
pub const LocalIssue = binding_paths.LocalIssue;
pub const ancestorKey = binding_paths.ancestorKey;
pub const rowCount = binding_paths.rowCount;

pub const Kind = enum { number, integer, toggle, option, list, text };
pub const ListEdit = enum { add, remove, up, down };
pub const Row = struct { key: Str, label: Str };

/// Borrowed from the current registry snapshot for one layout pass.
pub const ActionSchema = struct { schema: Value, provider_digest: Str = "" };

pub const Connections = struct {
    actionSchema: ?*const fn (*anyopaque, Allocator, Value, Value) anyerror!ActionSchema = null,
    constraint: ?*const fn (Allocator, Value) anyerror!Str = null,
    newRow: ?*const fn (*anyopaque, Allocator, Value, Value, Value, Value, []const Value, *?Str) anyerror!Value = null,
    decoration: ?*const fn (*anyopaque, Allocator, Str) anyerror!Value = null,
    local: ?*const fn (*anyopaque, Allocator, Value, Value, Str, ?Str) anyerror!Value = null,
    watchLocal: ?*const fn (*anyopaque, Allocator, Value, Value, Str) anyerror![32]u8 = null,
    watch: ?*const fn (*anyopaque, Allocator, Str, Value, i64, Str) anyerror![32]u8 = null,
    route: ?*const fn (*anyopaque, Allocator, i64, Str) anyerror![]const i64 = null,
    ptr: *anyopaque,
    entries: *const fn (*anyopaque, Allocator, Str, Value, i64, Str, ?Str) anyerror!Value,
};

/// The target composition supplies objects even when the displayed fields
/// belong to an editor or action. Never resolve target paths in the form.
pub const Logic = struct {
    schema: Value,
    values: Value,
    index: ?Index = null,
    connections: ?Connections = null,

    /// Scope absolute member sources to the composition, even in nested
    /// identity rows. Capture the paths on press, never once per paint.
    pub fn prepareRef(self: Logic, a: Allocator, field: Field) !Field {
        if (!eq(field.type_name, "ref") or field.path.len != field.name.len + 1) return field;
        var paths: std.ArrayList(Str) = .empty;
        try binding_paths.memberPaths(a, self.schema, self.values, "", field.path, &paths);
        if (paths.items.len == 0) return field;
        var result = field;
        const targets = try a.dupe(Target, field.targets);
        try paths.appendSlice(a, targets[0].dependents);
        targets[0].dependents = paths.items;
        result.targets = targets;
        return result;
    }

    fn resolveMember(self: Logic, a: Allocator, field: Field) !Field {
        var menu = field;
        if (eq(field.type_name, "member")) {
            if (std.mem.startsWith(u8, field.source, "/"))
                menu.source_id = try linkId(get(self.values, field.source[1..]) orelse return error.InvalidMemberSource);
            if (menu.source_id == 0 and menu.local_issue == .none) menu.local_issue = .no_source;
            menu.target = try a.print("#{d}/{s}", .{ menu.source_id, menu.collection });
        }
        return menu;
    }

    pub fn menuStamp(self: Logic, a: Allocator, field: Field) !?[32]u8 {
        const links = self.connections orelse return null;
        if (eq(field.type_name, "local")) {
            const read = links.watchLocal orelse return null;
            if (field.target.len == 0) return null;
            const list = (fieldAt(a, self, field.target, "", &.{}) catch |err| switch (err) {
                error.MissingTarget => return null,
                else => return err,
            }) orelse return null;
            return try read(links.ptr, a, list.schema, list.value, list.name);
        }
        const read = links.watch orelse return null;
        const menu = try self.resolveMember(a, field);
        return try read(links.ptr, a, field.type_name, field.formats, menu.source_id, menu.collection);
    }

    pub fn linked(self: Logic, a: Allocator, field: Field, full: bool) !Field {
        if (eq(field.type_name, "local")) return self.localMenu(a, field, full);
        var menu = try self.resolveMember(a, field);
        const entries = self.connections orelse return error.MissingEnvironment;
        if (full and eq(field.type_name, "member")) {
            if (entries.route) |trace| menu.route = try trace(entries.ptr, a, menu.source_id, menu.collection);
        }
        const items = try entries.entries(entries.ptr, a, field.type_name, field.formats, menu.source_id, menu.collection, if (full) null else try field.menuKey(a));
        return menu.fromEntries(a, items);
    }

    pub fn candidates(self: Logic, a: Allocator, field: Field) !Field {
        return self.localMenu(a, field, true);
    }

    fn localMenu(self: Logic, a: Allocator, field: Field, full: bool) !Field {
        if (!eq(field.type_name, "local")) return error.InvalidTarget;
        var menu = field;
        if (field.target.len != 0) {
            const source = fieldAt(a, self, field.target, "", &.{}) catch |err| switch (err) {
                error.MissingTarget => blk: {
                    menu.local_issue = .missing_parent;
                    break :blk null;
                },
                else => return err,
            };
            if (source) |list| {
                if (list.kind != .list) return error.InvalidTarget;
                if (self.connections) |links| if (links.local) |resolve| {
                    const selected = if (full) null else try field.menuKey(a);
                    return menu.fromEntries(a, try resolve(links.ptr, a, list.schema, list.value, list.name, selected));
                };
                // A standalone schema preview has no snapshot index. Resolve
                // duplicates before narrowing to the requested key.
                const selected = if (full) null else try field.menuKey(a);
                var names: std.StringHashMapUnmanaged(bool) = .empty;
                var items = Value{ .object = .empty };
                for (0..list.count()) |i| {
                    const row = list.rowAt(i);
                    const name = if (row.label.len == 0) try a.print("{s} {d}", .{ list.title, i + 1 }) else row.label;
                    const entry = try names.getOrPut(a, name);
                    entry.value_ptr.* = entry.found_existing;
                    if (selected) |key| if (!eq(key, row.key)) continue;
                    try items.object.put(a, row.key, .{ .string = name });
                }
                for (items.object.keys(), items.object.values()) |key, *title| {
                    if (names.get(title.string).? or eq(title.string, "无") or std.mem.indexOf(u8, title.string, " · @") != null)
                        title.string = try a.print("{s} · @{s}", .{ title.string, key });
                }
                return menu.fromEntries(a, items);
            } else if (menu.local_issue == .none) return error.InvalidTarget;
        }
        return menu.fromEntries(a, .{ .object = .empty });
    }
};

pub const Display = struct {
    decimals: u8 = 2,
    plus: bool = false,
    sensitivity: f64 = 0.01,
    style: Str = "",
    /// Equal distances multiply. Frequencies and times cover the whole track.
    log: bool = false,
    /// Visible lines of a longer text. One keeps the compact single line.
    lines: u8 = 1,
};

/// A presentation choice shared by fields, table rows and location lists.
/// Grow from the declared precision only where different values would have
/// the same label. At the Schema limit use round-trip scientific notation.
pub const Precision = struct {
    decimals: ?u8,
    pub const Buffer = [std.fmt.float.bufferSize(.decimal, f64)]u8;

    pub fn prefer(decimal_places: u8) Precision {
        return .{ .decimals = decimal_places };
    }

    pub fn distinguish(self: *Precision, one: f128, other: f128) void {
        const gap: f64 = @floatCast(@abs(one - other));
        if (gap == 0 or gap > 1) return;
        // Require at least half a displayed unit. A much smaller gap could
        // straddle a rounding boundary and then collapse at the next digit.
        const powers = [_]f64{ 1, 10, 100, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9, 1e10, 1e11, 1e12, 1e13, 1e14, 1e15 };
        var a: Buffer = undefined;
        var b: Buffer = undefined;
        while (self.decimals) |places| {
            const units = gap * powers[places];
            if (units > 1 or (units >= 0.5 and !eq(self.render(&a, one), self.render(&b, other)))) return;
            self.decimals = if (places == 15) null else places + 1;
        }
    }

    pub fn render(self: Precision, buffer: *Buffer, n: f128) Str {
        const options: std.fmt.float.Options = if (self.decimals) |places|
            .{ .mode = .decimal, .precision = places }
        else
            .{ .mode = .scientific };
        // Preserve all 64 integer bits, but never widen f64 rounding noise.
        if (n == @trunc(n) and n >= min_int and n <= max_int)
            return std.fmt.float.render(buffer, n, options) catch unreachable;
        return std.fmt.float.render(buffer, @as(f64, @floatCast(n)), options) catch unreachable;
    }
};

pub const Edit = union(enum) {
    /// Total displacement in parameter units since press.
    delta: f64,
    absolute: Value,
    reset,
    cancel,
};

pub const Field = struct {
    name: Str,
    title: Str,
    kind: Kind,
    path: Str = "",
    type_name: Str = "",
    description: Str = "",
    required: bool = false,
    target: Str = "",
    route: []const i64 = &.{},
    menu_stamp: ?[32]u8 = null,
    /// Immediate selector in this same object, even when it is still unset.
    prerequisite: Str = "",
    local_issue: LocalIssue = .none,
    formats: Value = .null,
    source: Str = "",
    source_id: i64 = 0,
    collection: Str = "",
    min_items: usize = 0,
    max_items: usize = std.math.maxInt(usize),
    item_default: Value = .{ .object = .empty },
    /// Borrowed from the declaration. Only used while painting this frame.
    schema: Value = .null,
    hint: Str = "",
    unit: Str = "",
    display: Display = .{},
    min: ?f128 = null,
    max: ?f128 = null,
    neutral: ?Value = null,
    default: Value = .null,
    options: []const Str = &.{},
    /// Parallel to options. Only an enum may give its choices titles.
    labels: []const Str = &.{},
    /// Only an explicit menu owns candidate rows. A list reads the
    /// visible rows directly from value, including the current labels.
    rows: []const Row = &.{},
    index: ?Index = null,
    targets: []const Target = &.{},
    /// The first actual JSON value, even for a mixed selection.
    value: Value = .null,
    mixed: bool = false,

    pub fn count(self: *const Field) usize {
        return self.value.array.items.len;
    }

    pub fn rowAt(self: *const Field, i: usize) Row {
        const row = self.value.array.items[i];
        const label = text(self.schema, "label", "");
        const title = text(row, label, "");
        const items = get(self.schema, "items") orelse .null;
        const spec = get(get(items, "fields") orelse .null, label) orelse .null;
        const titles = get(spec, "labels") orelse .null;
        return .{ .key = text(row, "$id", ""), .label = text(titles, title, title) };
    }

    pub fn position(self: *const Field, key: Str) ?usize {
        const items = self.value.array.items;
        if (self.index) |idx| return idx.find(idx.ptr, items, key);
        for (items, 0..) |row, i| if (eq(text(row, "$id", ""), key)) return i;
        return null;
    }

    fn fromEntries(self: Field, a: Allocator, items: Value) !Field {
        var menu = self;
        const rows = try a.alloc(Row, items.object.count());
        const offset: usize = if (self.required) 0 else 1;
        const keys = try a.alloc(Str, rows.len + offset);
        if (offset != 0) keys[0] = "";
        for (rows, items.object.keys(), items.object.values(), keys[offset..]) |*row, key, title, *option| {
            const name = if (title.string.len == 0) key else title.string;
            const label = if (self.kind == .integer) try a.print("#{s} · {s}", .{ key, name }) else name;
            row.* = .{ .key = key, .label = label };
            option.* = key;
        }
        menu.rows = rows;
        menu.options = keys;
        return menu;
    }

    /// What a person reads for a choice. Patches, scripts and MCP keep using
    /// the stored value.
    pub fn choiceTitle(self: Field, option: Str) Str {
        if (self.labels.len == self.options.len) {
            for (self.options, self.labels) |value, title| if (eq(value, option)) return title;
        }
        return option;
    }

    pub fn isColor(self: Field) bool {
        return self.kind == .text and eq(self.display.style, "color");
    }

    pub fn isKeyMenu(self: Field) bool {
        return eq(self.type_name, "local") or eq(self.type_name, "member") or eq(self.type_name, "resource");
    }

    pub fn menuKey(self: Field, a: Allocator) !Str {
        if (self.kind == .integer) {
            const id = try linkId(self.value);
            return if (id == 0) "" else a.print("{d}", .{id});
        }
        return self.value.string;
    }

    pub fn menuValue(self: Field, key: Str) !Value {
        if (self.kind == .integer)
            return .{ .integer = if (key.len == 0) 0 else try std.fmt.parseInt(i64, key, 10) };
        return .{ .string = key };
    }

    pub fn sameSelection(self: Field, current: Field) bool {
        if (self.targets.len != current.targets.len) return false;
        for (self.targets, current.targets) |before, now| {
            if (!eq(before.path, now.path) or !same(before.value, now.value)) return false;
        }
        return true;
    }

    /// Own all strings, paths and values independently of frame storage.
    pub fn snapshot(self: Field, a: Allocator) !Field {
        var copy = self;
        copy.schema = .null;
        copy.index = null;
        copy.hint = try a.dupe(u8, self.hint);
        copy.name = try a.dupe(u8, self.name);
        copy.title = try a.dupe(u8, self.title);
        copy.type_name = try a.dupe(u8, self.type_name);
        copy.description = try a.dupe(u8, self.description);
        copy.target = try a.dupe(u8, self.target);
        copy.route = try a.dupe(i64, self.route);
        copy.prerequisite = try a.dupe(u8, self.prerequisite);
        copy.formats = try clone(a, self.formats);
        copy.source = try a.dupe(u8, self.source);
        copy.collection = try a.dupe(u8, self.collection);
        copy.unit = try a.dupe(u8, self.unit);
        copy.display.style = try a.dupe(u8, self.display.style);
        copy.default = try clone(a, self.default);
        copy.item_default = try clone(a, self.item_default);
        if (self.neutral) |v| copy.neutral = try clone(a, v);
        const options = try a.alloc(Str, self.options.len);
        for (self.options, options) |v, *out| out.* = try a.dupe(u8, v);
        copy.options = options;
        const labels = try a.alloc(Str, self.labels.len);
        for (self.labels, labels) |v, *out| out.* = try a.dupe(u8, v);
        copy.labels = labels;
        const rows = try a.alloc(Row, self.rows.len);
        for (self.rows, rows) |row, *out| {
            out.* = .{ .key = try a.dupe(u8, row.key), .label = try a.dupe(u8, row.label) };
        }
        copy.rows = rows;
        const targets = try a.alloc(Target, self.targets.len);
        for (self.targets, targets) |t, *out| {
            const dependents = try a.alloc(Str, t.dependents.len);
            for (dependents, t.dependents) |*name, dep| name.* = try a.dupe(u8, dep);
            out.* = .{ .path = try a.dupe(u8, t.path), .value = try clone(a, t.value), .dependents = dependents };
        }
        copy.targets = targets;
        copy.path = targets[0].path;
        copy.value = targets[0].value;
        return copy;
    }

    pub fn format(self: Field, a: Allocator) !Str {
        if (self.mixed) return "—";
        return switch (self.kind) {
            .number, .integer => self.formatRange(a, try number(self.value), null),
            .toggle => if (self.value.bool) "On" else "Off",
            .option => self.value.string,
            .text => if (self.value == .array)
                std.json.Stringify.valueAlloc(a, self.value, .{})
            else
                self.value.string,
            .list => std.fmt.allocPrint(a, "{d}", .{self.count()}),
        };
    }

    /// Keep user text byte-for-byte. Only numerical and structured input
    /// use a parser. The core validates array contents and references.
    pub fn parseInput(self: Field, a: Allocator, raw: Str) !Value {
        const trimmed = std.mem.trim(u8, raw, " \t\r\n");
        const value: Value = switch (self.kind) {
            .text => if (eq(self.type_name, "array")) try json(a, raw) else .{ .string = raw },
            .option => .{ .string = raw },
            .integer => .{ .integer = std.fmt.parseInt(i64, trimmed, 10) catch return error.InvalidValue },
            .number => if (std.fmt.parseInt(i64, trimmed, 10)) |n|
                .{ .integer = n }
            else |_|
                .{ .float = std.fmt.parseFloat(f64, trimmed) catch return error.InvalidValue },
            .toggle => try json(a, trimmed),
            .list => return error.InvalidEdit,
        };
        return self.checked(value);
    }

    /// Show the actual endpoints, including per-object clamping at either bound.
    pub fn previewFormat(self: Field, a: Allocator, delta: f64) !Str {
        if (self.targets.len == 0) return error.InvalidEdit;
        var low = std.math.inf(f128);
        var high = -std.math.inf(f128);
        for (self.targets) |target| {
            const n = try number(try self.drag(target.value, delta));
            low = @min(low, n);
            high = @max(high, n);
        }
        return self.formatRange(a, low, if (low == high) null else high);
    }

    fn formatRange(self: Field, a: Allocator, low: f128, high: ?f128) !Str {
        return self.formatNumbers(a, low, high, Precision.prefer(self.display.decimals));
    }

    fn formatNumbers(self: Field, a: Allocator, low: f128, high: ?f128, preferred: Precision) !Str {
        var first: Precision.Buffer = undefined;
        var last: Precision.Buffer = undefined;
        var precision = preferred;
        precision.distinguish(@abs(low), 0);
        if (high) |end| {
            precision.distinguish(@abs(end), 0);
            precision.distinguish(low, end);
        }
        return std.fmt.allocPrint(a, "{s}{s}{s}{s}{s}{s}{s}", .{
            if (self.display.plus and low > 0) "+" else "",
            precision.render(&first, low),
            if (high != null) " … " else "",
            if (self.display.plus and (high orelse 0) > 0) "+" else "",
            if (high) |v| precision.render(&last, v) else "",
            if (self.unit.len == 0) "" else " ",
            self.unit,
        });
    }

    /// A schema may require an initial value (e.g. min > 0 without
    /// a default). Such a field is editable, but has no valid reset target.
    pub fn canReset(self: Field) bool {
        _ = self.checked(self.neutral orelse self.default) catch return false;
        return true;
    }

    /// Clearing a name, a link or a file is an ordinary edit with its own
    /// control. A separate way back only helps where there is a default.
    pub fn resettable(self: Field) bool {
        if (eq(self.type_name, "ref") or eq(self.type_name, "asset") or self.isKeyMenu()) return false;
        if (self.kind == .text and self.default == .string and self.default.string.len == 0) return false;
        return self.changed();
    }

    pub fn changed(self: Field) bool {
        return self.canReset() and (self.mixed or !same(self.value, self.neutral orelse self.default));
    }

    /// Pure computation. The core merges the entire array against the original
    /// revision and supplies validation, conflict reporting and a single undo.
    pub fn patches(self: Field, a: Allocator, edit: Edit) !Value {
        var result = std.json.Array.init(a);
        if (edit == .cancel) return .{ .array = result };
        if (self.kind == .list or self.targets.len == 0) return error.InvalidEdit;
        const absolute = switch (edit) {
            .absolute => |v| try self.checked(v),
            .reset => try self.checked(self.neutral orelse self.default),
            .delta => null,
            .cancel => unreachable,
        };
        for (self.targets) |target| {
            const next = absolute orelse try self.drag(target.value, edit.delta);
            if (same(target.value, next)) continue;
            try appendPatch(a, &result, "replace", target.path, next);
            // A key belongs to one parent, even if the new parent has a
            // child with the same key. Clear descendants in this same edit.
            for (target.dependents) |dep| {
                try appendPatch(a, &result, "replace", dep, .{ .string = "" });
            }
        }
        return .{ .array = result };
    }

    /// Use the same observed revision as this list snapshot. Reordering
    /// preserves all row keys. The core merges independent changes by key.
    pub fn listPatches(self: Field, a: Allocator, keys: []const Str, edit: ListEdit) !Value {
        if (self.kind != .list) return error.InvalidEdit;
        var result = std.json.Array.init(a);
        if (edit == .add) {
            if (self.count() >= self.max_items) return error.OutOfRange;
            const path = try std.fmt.allocPrint(a, "{s}/-", .{self.path});
            try appendPatch(a, &result, "add", path, self.item_default);
            return .{ .array = result };
        }
        if (keys.len == 0) return .{ .array = result };
        var wanted: std.StringHashMapUnmanaged(void) = .empty;
        defer wanted.deinit(a);
        for (keys) |key| if ((try wanted.getOrPut(a, key)).found_existing) return error.DuplicateKey;
        var matched: usize = 0;
        for (self.value.array.items) |row| {
            if (wanted.contains(try rowKey(row))) matched += 1;
        }
        if (matched != keys.len) return error.MissingTarget;
        if (edit == .remove) {
            if (self.count() - matched < self.min_items) return error.OutOfRange;
            for (keys) |key| {
                const path = try std.fmt.allocPrint(a, "{s}/@{s}", .{ self.path, key });
                try appendPatch(a, &result, "remove", path, null);
            }
        } else {
            // Walk in movement order. A contiguous block crosses its nearest
            // unselected neighbor once, keeping the order within each block.
            var ordered = try std.json.Array.initCapacity(a, self.count());
            ordered.appendSliceAssumeCapacity(self.value.array.items);
            const items = ordered.items;
            var moved = false;
            for (1..items.len) |step| {
                const i = if (edit == .up) step else items.len - step - 1;
                const j = if (edit == .up) i - 1 else i + 1;
                if (wanted.contains(try rowKey(items[i])) and !wanted.contains(try rowKey(items[j]))) {
                    std.mem.swap(Value, &items[i], &items[j]);
                    moved = true;
                }
            }
            if (moved) try appendPatch(a, &result, "replace", self.path, .{ .array = ordered });
        }
        return .{ .array = result };
    }

    fn drag(self: Field, start: Value, delta: f64) !Value {
        if (self.kind != .number and self.kind != .integer) return error.InvalidEdit;
        if (eq(self.type_name, "asset") or eq(self.type_name, "ref")) return error.InvalidEdit;
        if (!std.math.isFinite(delta)) return error.InvalidValue;
        const step = if (self.kind == .integer) @round(delta) else delta;
        if (step == 0) return start;
        var n = try number(start) + step;
        if (self.display.log and self.kind == .number) n = try number(start) * @exp(step);
        if (self.kind == .integer) {
            const lo = @max(@ceil(self.min orelse min_int), min_int);
            const hi = @min(@floor(self.max orelse max_int), max_int);
            return .{ .integer = @intFromFloat(std.math.clamp(n, lo, hi)) };
        }
        if (self.min) |lo| n = @max(lo, n);
        if (self.max) |hi| n = @min(hi, n);
        if (start == .integer and n == @trunc(n) and n >= min_int and n <= max_int)
            return .{ .integer = @intFromFloat(n) };
        return self.checked(.{ .float = @floatCast(n) });
    }

    fn checked(self: Field, value: Value) !Value {
        switch (self.kind) {
            .number, .integer => {
                const n = try number(value);
                if (self.min) |lo| if (n < lo) return error.OutOfRange;
                if (self.max) |hi| if (n > hi) return error.OutOfRange;
                if (self.kind == .integer) {
                    if (n != @trunc(n) or n < min_int or n > max_int) return error.InvalidValue;
                    return .{ .integer = @intFromFloat(n) };
                }
            },
            .toggle => if (value != .bool) return error.InvalidValue,
            .text => {
                if (eq(self.type_name, "array")) {
                    if (value != .array) return error.InvalidValue;
                    const len = value.array.items.len;
                    if (len < self.min_items or len > self.max_items) return error.OutOfRange;
                } else {
                    if (value != .string) return error.InvalidValue;
                    if (self.isKeyMenu()) {
                        if (value.string.len == 0 and !self.required) return value;
                        const key = if (eq(self.type_name, "resource")) blk: {
                            const slash = std.mem.indexOfScalar(u8, value.string, '/') orelse return error.InvalidKey;
                            if (slash == 0) return error.InvalidKey;
                            break :blk value.string[slash + 1 ..];
                        } else value.string;
                        try checkKey(key);
                    }
                }
            },
            .option => {
                if (value != .string) return error.InvalidValue;
                for (self.options) |option| {
                    if (eq(value.string, option)) return value;
                }
                return error.InvalidValue;
            },
            .list => return error.InvalidEdit,
        }
        return value;
    }
};

fn appendPatch(a: Allocator, out: *std.json.Array, op: Str, path: Str, value: ?Value) !void {
    var patch: Value = .{ .object = .empty };
    try patch.object.put(a, "op", .{ .string = op });
    try patch.object.put(a, "path", .{ .string = try a.dupe(u8, path) });
    if (value) |v| try patch.object.put(a, "value", try clone(a, v));
    try out.append(patch);
}

pub fn clone(a: Allocator, v: Value) Allocator.Error!Value {
    switch (v) {
        .string => return .{ .string = try a.dupe(u8, v.string) },
        .number_string => return .{ .number_string = try a.dupe(u8, v.number_string) },
        .object => {
            var copy: Value = .{ .object = .empty };
            for (v.object.keys(), v.object.values()) |key, child|
                try copy.object.put(a, try a.dupe(u8, key), try clone(a, child));
            return copy;
        },
        .array => {
            var copy = try std.json.Array.initCapacity(a, v.array.items.len);
            for (v.array.items) |child| copy.appendAssumeCapacity(try clone(a, child));
            return .{ .array = copy };
        },
        else => return v,
    }
}

// Compare JSON i64 and f64 exactly, including at the limits of the i64 range.
const min_int: f128 = std.math.minInt(i64);
const max_int: f128 = std.math.maxInt(i64);

fn linkId(v: Value) !i64 {
    const n = try number(v);
    if (n != @trunc(n) or n < 0 or n > 9007199254740991) return error.InvalidReferenceId;
    return @intFromFloat(n);
}

pub fn number(v: Value) !f128 {
    return switch (v) {
        .integer => |n| @floatFromInt(n),
        .float => |n| if (std.math.isFinite(n)) n else error.InvalidValue,
        else => error.InvalidValue,
    };
}

fn same(a: Value, b: Value) bool {
    return switch (a) {
        .integer, .float => (number(a) catch return false) == (number(b) catch return false),
        .string => |s| b == .string and eq(s, b.string),
        .bool => |v| b == .bool and v == b.bool,
        .null => b == .null,
        .number_string => b == .number_string and eq(a.number_string, b.number_string),
        .array => {
            if (b != .array or a.array.items.len != b.array.items.len) return false;
            for (a.array.items, b.array.items) |x, y| if (!same(x, y)) return false;
            return true;
        },
        .object => {
            if (b != .object or a.object.count() != b.object.count()) return false;
            for (a.object.keys(), a.object.values()) |key, child|
                if (!same(child, b.object.get(key) orelse return false)) return false;
            return true;
        },
    };
}

fn controlKind(schema: Value) ?Kind {
    const t = text(schema, "type", "");
    if (eq(t, "number")) return .number;
    if (eq(t, "integer") or eq(t, "ref") or eq(t, "asset")) return .integer;
    if (eq(t, "boolean")) return .toggle;
    if (eq(t, "string")) return if (get(schema, "enum") != null) .option else .text;
    if (eq(t, "array")) return if (identity(schema)) .list else .text;
    if (eq(t, "local") or eq(t, "member") or eq(t, "resource")) return .text;
    return null;
}

/// Only prepares an action's editable form. Missing required connections
/// remain empty until the author supplies them. Execution always validates
/// the arguments in the core against the current environment.
pub fn defaults(a: Allocator, schema: Value) !Value {
    return formValue(a, schema, null);
}

fn formValue(a: Allocator, schema: Value, input: ?Value) anyerror!Value {
    const value = input orelse get(schema, "default");
    if (get(schema, "fields")) |fields| {
        if (fields != .object) return error.InvalidSchema;
        var out: Value = .{ .object = .empty };
        for (fields.object.keys(), fields.object.values()) |name, child| {
            const override = if (value) |v| get(v, name) else null;
            try out.object.put(a, try a.dupe(u8, name), try formValue(a, child, override));
        }
        return out;
    }
    if (value) |v| return clone(a, v);
    const t = text(schema, "type", "");
    if (eq(t, "array")) return .{ .array = std.json.Array.init(a) };
    return switch (controlKind(schema) orelse return error.InvalidSchema) {
        .number, .integer => .{ .integer = 0 },
        .toggle => .{ .bool = false },
        .option, .text => .{ .string = "" },
        .list => unreachable,
    };
}

fn describe(a: Allocator, name: Str, schema: Value) !Field {
    const kind = controlKind(schema) orelse return error.InvalidPath;
    const t = text(schema, "type", "");
    var field: Field = .{
        .name = name,
        .schema = schema,
        .title = text(schema, "title", name),
        .kind = kind,
        .type_name = t,
        .description = text(schema, "description", ""),
        .formats = get(schema, "format") orelse .null,
        .source = text(schema, "source", ""),
        .collection = text(schema, "collection", ""),
        .required = if (get(schema, "required")) |required| required == .bool and required.bool else false,
    };
    if (eq(t, "array")) {
        if (get(schema, "minItems")) |v| field.min_items = @intFromFloat(try number(v));
        if (get(schema, "maxItems")) |v| field.max_items = @intFromFloat(try number(v));
    }
    switch (kind) {
        .number, .integer => {
            if (eq(t, "asset") or eq(t, "ref")) {
                field.min = if (field.required) 1 else 0;
                field.max = 9007199254740991;
            }
            field.unit = text(schema, "unit", "");
            if (get(schema, "min")) |v| field.min = try number(v);
            if (get(schema, "max")) |v| field.max = try number(v);
            if (get(schema, "neutral")) |v| field.neutral = try field.checked(v);
            field.default = if (get(schema, "default")) |v| try field.checked(v) else .{ .integer = 0 };
            if (kind == .integer) field.display = .{ .decimals = 0, .sensitivity = 1 };
            if (get(schema, "display")) |display| {
                if (display != .object) return error.InvalidDisplay;
                if (get(display, "decimals")) |v| {
                    const n = try number(v);
                    if (n != @trunc(n) or n < 0 or n > 15) return error.InvalidDisplay;
                    field.display.decimals = @intFromFloat(n);
                }
                if (get(display, "sensitivity")) |v| {
                    field.display.sensitivity = @floatCast(try number(v));
                    if (field.display.sensitivity <= 0) return error.InvalidDisplay;
                }
                if (get(display, "plus")) |v| {
                    if (v != .bool) return error.InvalidDisplay;
                    field.display.plus = v.bool;
                }
                field.display.style = text(display, "style", "");
                field.display.log = eq(text(display, "scale", ""), "log") and (field.min orelse 0) > 0 and field.max != null;
            }
        },
        .toggle => field.default = try field.checked(get(schema, "default") orelse .{ .bool = false }),
        .text => {
            field.default = get(schema, "default") orelse if (eq(t, "array"))
                Value{ .array = std.json.Array.init(a) }
            else
                Value{ .string = "" };
            if (get(schema, "display")) |display| {
                field.display.style = text(display, "style", "");
                if (get(display, "lines")) |v| field.display.lines = @intFromFloat(std.math.clamp(try number(v), 1, 12));
            }
        },
        .option => {
            const options = get(schema, "enum").?;
            if (options != .array) return error.InvalidValue;
            const names = try a.alloc(Str, options.array.items.len);
            for (names, options.array.items) |*out, option| {
                if (option != .string) return error.InvalidValue;
                out.* = option.string;
            }
            field.options = names;
            if (get(schema, "labels")) |labels| {
                const titles = try a.alloc(Str, names.len);
                var seen: std.StringHashMapUnmanaged(bool) = .empty;
                for (titles, names) |*out, option| {
                    out.* = text(labels, option, option);
                    const entry = try seen.getOrPut(a, out.*);
                    entry.value_ptr.* = entry.found_existing;
                }
                for (titles, names) |*out, option| {
                    if (seen.get(out.*).? or std.mem.indexOf(u8, out.*, " · @") != null) out.* = try a.print("{s} · @{s}", .{ out.*, option });
                }
                field.labels = titles;
            }
            field.default = if (get(schema, "default")) |v| try field.checked(v) else .{ .string = "" };
        },
        .list => {
            const items = get(schema, "items") orelse return error.InvalidSchema;
            if (get(items, "default")) |v| field.item_default = v;
        },
    }
    return field;
}

fn bind(a: Allocator, name: Str, scope: Scope, parent: Scope) !?Field {
    if (scope.targets.len == 0) return null;
    var field = try describe(a, name, scope.schema);
    field.targets = scope.targets;
    field.path = scope.targets[0].path;
    field.value = scope.targets[0].value;
    if (field.kind == .list) {
        // A child list has its own key space inside each parent.
        if (scope.targets.len != 1) return null;
        if (field.value != .array) return error.InvalidValue;
        field.index = binding_paths.forArray(scope.index, field.value.array.items);
        if (field.index == null) {
            // A draft or an unindexed short array has no proof of unique
            // keys yet. Never accept an invalid row just because it's hidden.
            var seen: std.StringHashMapUnmanaged(void) = .empty;
            defer seen.deinit(a);
            try seen.ensureTotalCapacity(a, @intCast(field.count()));
            for (field.value.array.items) |item| {
                if (seen.getOrPutAssumeCapacity(try rowKey(item)).found_existing) return error.DuplicateKey;
            }
        }
    } else {
        if (eq(field.type_name, "local") or eq(field.type_name, "ref"))
            try binding_paths.bindParent(a, &field, scope.schema, parent);
        if (eq(field.type_name, "member") and !std.mem.startsWith(u8, field.source, "/")) {
            field.prerequisite = field.source;
            const first = get(parent.targets[0].value, field.source) orelse return error.InvalidMemberSource;
            field.source_id = try linkId(first);
            for (parent.targets[1..]) |other| {
                if (!same(first, get(other.value, field.source) orelse return error.InvalidMemberSource)) {
                    field.source_id = 0;
                    field.local_issue = .mixed_sources;
                    break;
                }
            }
        }
        for (scope.targets) |target| {
            // An unfilled action argument may still be at the implicit
            // empty value. It remains editable but cannot pass submission.
            const pending = field.required and target.value == .string and target.value.string.len == 0;
            if (!pending and !same(target.value, field.default)) _ = try field.checked(target.value);
            if (!same(target.value, field.value)) field.mixed = true;
        }
    }
    return field;
}

/// A new object with its required connections already made. The host refuses
/// an incomplete one, so without this a person could never add it at all.
pub const Wiring = struct {
    value: Value,
    /// Title of a connection nothing in this environment can fill yet.
    missing: ?Str = null,
};

pub fn newRow(a: Allocator, logic: Logic, spec: Value, start: Value, siblings: []const Value) !Wiring {
    const connections = logic.connections orelse return .{ .value = start };
    const make = connections.newRow orelse return .{ .value = start };
    var missing: ?Str = null;
    const value = try make(connections.ptr, a, logic.schema, logic.values, spec, start, siblings, &missing);
    return .{ .value = value, .missing = missing };
}

/// An unnamed track is best known by what plays on it.
pub fn sourceTitle(a: Allocator, connections: Connections, field: Field, index: usize) !Str {
    if (get(field.schema, "summary") != null) return "";
    const row = field.value.array.items[index];
    const fields = get(get(field.schema, "items") orelse .null, "fields") orelse return "";
    for (fields.object.keys(), fields.object.values()) |name, spec| {
        if (!eq(text(spec, "type", ""), "ref")) continue;
        const id = linkId(get(row, name) orelse continue) catch continue;
        if (id == 0) continue;
        const found = try connections.entries(connections.ptr, a, "ref", get(spec, "format") orelse .null, 0, "", try a.print("{d}", .{id}));
        if (found.object.count() != 0) return found.object.values()[0].string;
    }
    return "";
}

/// A row without a name of its own still has to be recognizable. Read its
/// first few simple fields, in the order the author declared them.
pub fn summary(a: Allocator, field: Field, index: usize) !Str {
    if (field.kind != .list or index >= field.value.array.items.len) return "";
    const row = field.value.array.items[index];
    const fields = get(get(field.schema, "items") orelse .null, "fields") orelse return "";
    var out: std.ArrayList(u8) = .empty;
    var used: usize = 0;
    // The author knows which fields tell rows apart. Without that hint take
    // the first few simple ones.
    const chosen = get(field.schema, "summary") orelse Value.null;
    const names = if (chosen == .array) blk: {
        const list = try a.alloc(Str, chosen.array.items.len);
        for (list, chosen.array.items) |*out_name, v| out_name.* = v.string;
        break :blk list;
    } else fields.object.keys();
    for (names) |name| {
        const spec = get(fields, name) orelse continue;
        const kind = controlKind(spec) orelse continue;
        const t = text(spec, "type", "");
        if (kind == .list or kind == .toggle or eq(t, "array") or eq(t, "ref") or eq(t, "asset") or eq(t, "local") or eq(t, "member") or eq(t, "resource")) continue;
        var item = try describe(a, name, spec);
        item.value = get(row, name) orelse continue;
        const value = switch (kind) {
            .option => item.choiceTitle(item.value.string),
            .number => blk: {
                // Long lists mount only visible rows. Never scan the table
                // for each row when its immediate neighbours are sufficient.
                const rows = field.value.array.items;
                const here = try number(item.value);
                var p = Precision.prefer(item.display.decimals);
                for (rows[index -| 1..@min(index + 2, rows.len)]) |neighbour| {
                    const other = get(neighbour, name) orelse continue;
                    p.distinguish(here, try number(other));
                }
                break :blk try item.formatNumbers(a, here, null, p);
            },
            else => try item.format(a),
        };
        if (value.len == 0) continue;
        if (used != 0) try out.appendSlice(a, "   ");
        // "X / 宽" explains the unit in the form. A row only has room for "X".
        const end = std.mem.indexOf(u8, item.title, " / ") orelse item.title.len;
        try out.appendSlice(a, item.title[0..end]);
        try out.append(a, ' ');
        try out.appendSlice(a, value);
        used += 1;
        if (used == 3 and chosen != .array) break;
    }
    return out.items;
}

/// Bind one layout node. Each @ follows the selected list's ancestor chain.
/// Explicit @keys work independently of the current selection.
pub fn fieldAt(a: Allocator, source: Logic, path: Str, selected_path: Str, keys: []const Str) !?Field {
    const slash = std.mem.findScalarLast(u8, path, '/') orelse return error.InvalidPath;
    const name = path[slash + 1 ..];
    if (name.len == 0) return error.InvalidPath;
    const parent = try binding_paths.resolve(a, source, path[0..slash], selected_path, keys) orelse return null;
    return bind(a, name, try parent.child(a, name), parent);
}

/// Use an empty path and no keys for the root. A list path such as
/// /tracks/@vocal/notes selects rows by key, in the caller's selection order.
/// A missing or duplicate target rejects the selection as a whole.
pub fn panel(a: Allocator, source: Logic, list_path: Str, keys: []const Str) ![]const Field {
    var scope = try binding_paths.resolve(a, source, list_path, "", &.{}) orelse return error.InvalidPath;
    if (identity(scope.schema)) {
        if (keys.len == 0) return &.{};
        scope = try scope.rows(a, keys);
    } else if (keys.len != 0) return error.InvalidPath;
    var result: std.ArrayList(Field) = .empty;
    try collect(a, &result, scope, "");
    return result.items;
}

fn collect(a: Allocator, result: *std.ArrayList(Field), scope: Scope, prefix: Str) anyerror!void {
    const fields = get(scope.schema, "fields") orelse return error.InvalidPath;
    if (fields != .object) return error.InvalidPath;
    try result.ensureUnusedCapacity(a, fields.object.count());
    for (fields.object.keys(), fields.object.values()) |name, spec| {
        const child = try scope.child(a, name);
        const title = text(spec, "title", name);
        const caption = if (prefix.len == 0) title else try std.fmt.allocPrint(a, "{s} / {s}", .{ prefix, title });
        if (eq(text(spec, "type", ""), "object")) {
            try collect(a, result, child, caption);
        } else if (try bind(a, name, child, scope)) |field| {
            var entry = field;
            entry.title = caption;
            try result.append(a, entry);
        }
    }
}

fn json(a: Allocator, source: Str) !Value {
    return std.json.parseFromSliceLeaky(Value, a, source, .{ .allocate = .alloc_always });
}

test {
    _ = @import("binding_tests.zig");
}

test "a logarithmic field moves by ratios and stops at its ends" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try std.json.parseFromSliceLeaky(Value, a,
        \\{"type":"number","min":20,"max":20000,"default":200,"display":{"scale":"log","decimals":0,"sensitivity":0.02}}
    , .{});
    var field = try describe(a, "hz", schema);
    try t.expect(field.display.log);
    try t.expectEqual(400, try number(try field.drag(.{ .integer = 200 }, @log(2.0))));
    try t.expectEqual(20, try number(try field.drag(.{ .integer = 200 }, -9)));
    try t.expectEqual(20000, try number(try field.drag(.{ .integer = 200 }, 9)));
}

test "formatting neighbours, small units and a logarithmic edit never quantizes stored data" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a,
        \\{"type":"object","fields":{"rows":{"type":"array","identity":true,"summary":["level"],"items":{
        \\ "type":"object","fields":{"level":{"type":"number","title":"增益","unit":"dB","display":{"decimals":2}}}}}}}
    );
    const logic = try json(a,
        \\{"rows":[{"$id":"a","level":1.0001},{"$id":"b","level":1.0002}]}
    );
    const rows = (try panel(a, .{ .schema = schema, .values = logic }, "", &.{}))[0];
    try t.expectEqualStrings("增益 1.0001 dB", try summary(a, rows, 0));
    try t.expectEqualStrings("增益 1.0002 dB", try summary(a, rows, 1));
    const level = (try panel(a, .{ .schema = schema, .values = logic }, "/rows", &.{ "a", "b" }))[0];
    try t.expectEqualStrings("1.0001 … 1.0002 dB", try level.previewFormat(a, 0));
    var field = (try panel(a, .{ .schema = schema, .values = logic }, "/rows", &.{"a"}))[0];
    field.value = .{ .float = -0.0004 };
    try t.expectEqualStrings("-0.0004 dB", try field.format(a));
    field.display = .{ .log = true, .decimals = 0 };
    const drag = try field.drag(.{ .float = 20.1 }, 0.001);
    try t.expectApproxEqAbs(20.1 * @exp(@as(f64, 0.001)), drag.float, 1e-12);
}

test "a group stays distinct across decimal boundaries including tiny values" {
    const t = std.testing;
    var p = Precision.prefer(3);
    p.distinguish(0.000499999, 0.000500001);
    try t.expectEqual(@as(?u8, 9), p.decimals);
    p.distinguish(0, 1e-100);
    try t.expectEqual(@as(?u8, null), p.decimals);
    var buf: Precision.Buffer = undefined;
    try t.expectEqualStrings("1e-100", p.render(&buf, 1e-100));
}
