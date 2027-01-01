//! Logic and action schemas. Check declarations at registration, then normalize
//! complete drafts in the caller's arena before following graph references.
const std = @import("std");
const reference = @import("reference.zig");
const j = @import("values.zig");
const V = j.V;
const A = j.A;
const S = j.S;
const eq = j.eq;
const get = j.get;
const need = j.field;
const string = j.text;
const text = j.str;
pub const Kind = enum { number, integer, boolean, string, object, array, ref, asset, local, member, resource };
const max_id = 9_007_199_254_740_991;

pub fn flag(v: V, key: S) !bool {
    const x = get(v, key) orelse return false;
    return if (x == .bool) x.bool else error.ExpectedBoolean;
}

pub fn kind(node: V) !Kind {
    return std.meta.stringToEnum(Kind, try text(node, "type")) orelse error.UnknownSchemaType;
}

pub fn fieldName(s: S) bool {
    if (s.len == 0 or !std.ascii.isAlphabetic(s[0])) return false;
    for (s[1..]) |c| if (!std.ascii.isAlphanumeric(c) and c != '_') return false;
    return true;
}

pub fn formatName(s: S) bool {
    if (s.len == 0 or s.len > 180 or !std.ascii.isAlphabetic(s[0])) return false;
    for (s[1..]) |c| if (!std.ascii.isAlphanumeric(c) and c != '_' and c != '-' and c != '.') return false;
    return true;
}

pub fn validKey(s: S) bool {
    if (s.len == 0 or s.len > 64) return false;
    for (s) |c| if (!std.ascii.isAlphanumeric(c) and c != '_' and c != '-') return false;
    return true;
}

pub fn integer(v: V) !i64 {
    if (v == .integer) return v.integer;
    if (v != .float or !(v.float >= -0x1p63 and v.float < 0x1p63) or @trunc(v.float) != v.float)
        return error.ExpectedInteger;
    return @intFromFloat(v.float);
}

// Use a wider comparison type so consecutive i64 values above 2^53 remain distinct.
pub fn number(v: V) !f128 {
    if (v == .integer) return @floatFromInt(v.integer);
    if (v == .float and std.math.isFinite(v.float)) return v.float;
    return error.ExpectedNumber;
}

fn limit(node: V, key: S, fallback: u64) !u64 {
    const value = get(node, key) orelse return fallback;
    const n = try integer(value);
    return if (n >= 0) @intCast(n) else error.InvalidArrayBounds;
}

fn choices(a: A, items: V, formats: bool) !void {
    if (items != .array or items.array.items.len == 0) return error.ExpectedChoices;
    var seen: std.StringHashMapUnmanaged(void) = .empty;
    for (items.array.items) |item| {
        const s = try string(item);
        if (formats and !formatName(s)) return error.InvalidFormatName;
        if ((try seen.getOrPut(a, s)).found_existing) return error.DuplicateChoice;
    }
}

// Titles change only what people read. The stored value stays the enum entry,
// so renaming a choice never rewrites a composition.
fn checkLabels(options: V, labels: V) !void {
    if (labels != .object) return error.ExpectedLabels;
    for (labels.object.keys(), labels.object.values()) |key, title| {
        if ((try string(title)).len == 0) return error.EmptyTitle;
        for (options.array.items) |option| {
            if (eq(option.string, key)) break;
        } else return error.NotInEnum;
    }
}

fn checkTextDisplay(display: V) !void {
    if (display != .object) return error.ExpectedDisplayObject;
    for (display.object.keys(), display.object.values()) |key, v| {
        if (eq(key, "lines")) {
            const count = try integer(v);
            if (count < 1 or count > 12) return error.InvalidLines;
        } else if (eq(key, "style")) {
            if (!eq(try string(v), "color")) return error.UnknownTextStyle;
        } else return error.UnknownDisplayProperty;
    }
}

fn checkDisplay(display: V) !void {
    if (display != .object) return error.ExpectedDisplayObject;
    for (display.object.keys(), display.object.values()) |key, v| {
        if (eq(key, "decimals")) {
            const count = try integer(v);
            if (count < 0 or count > 15) return error.InvalidDecimals;
        } else if (eq(key, "plus")) {
            if (v != .bool) return error.ExpectedBoolean;
        } else if (eq(key, "sensitivity")) {
            if (try number(v) <= 0) return error.InvalidSensitivity;
        } else if (eq(key, "style")) {
            _ = try string(v);
        } else if (eq(key, "scale")) {
            if (!eq(try string(v), "log")) return error.UnknownScale;
        } else return error.UnknownDisplayProperty;
    }
}

pub fn selector(part: S) !S {
    if (part.len < 3 or part[0] != '{' or part[part.len - 1] != '}') return error.InvalidTarget;
    const name = part[1 .. part.len - 1];
    if (!fieldName(name)) return error.InvalidTarget;
    return name;
}

// In /tracks/{track}/clips, "track" must itself select from /tracks.
fn checkTarget(root: V, siblings: V, path: S) !void {
    if (path.len < 2 or path[0] != '/') return error.InvalidTarget;
    var cursor = root;
    var parts = std.mem.splitScalar(u8, path[1..], '/');
    var offset: usize = 0;
    var after_selector = false;
    while (parts.next()) |part| {
        if (fieldName(part)) {
            if (cursor != .null) {
                if (try kind(cursor) != .object) return error.InvalidTarget;
                cursor = try need(try need(cursor, "fields"), part);
            }
            after_selector = false;
        } else {
            // Even with no target package, selectors are part of this form.
            // Check the sibling name and exact parent binding immediately.
            if (after_selector or offset == 0) return error.InvalidTarget;
            if (cursor != .null) {
                if (try kind(cursor) != .array or !try flag(cursor, "identity")) return error.InvalidTarget;
                cursor = try need(cursor, "items");
            }
            if (std.mem.startsWith(u8, part, "@")) {
                if (!validKey(part[1..])) return error.InvalidRowKey;
            } else {
                const peer = try need(siblings, try selector(part));
                if (try kind(peer) != .local or !eq(try text(peer, "target"), path[0..offset]))
                    return error.InvalidTarget;
            }
            after_selector = true;
        }
        offset += part.len + 1;
    }
    if (after_selector or (cursor != .null and (try kind(cursor) != .array or !try flag(cursor, "identity"))))
        return error.InvalidTarget;
}

pub fn sourceField(root: V, siblings: V, source: S) !V {
    const absolute = std.mem.startsWith(u8, source, "/");
    const name = if (absolute) source[1..] else source;
    if (!fieldName(name)) return error.InvalidMemberSource;
    return need(if (absolute) root else siblings, name);
}

const Trace = struct {
    a: A,
    location: *S,
    implementation: bool,

    fn child(self: Trace, key: S) !S {
        const saved = self.location.*;
        self.location.* = try self.a.print("{s}.{s}", .{ saved, key });
        return saved;
    }
};

fn checkNode(a: A, node: V, root: V, siblings: V, depth: usize, trace: Trace) anyerror!void {
    if (depth > 512) return error.SchemaTooDeep;
    const t = try kind(node);
    // Reject caller-relative selections at their declaration, before
    // resolving a private target path against an unrelated schema.
    if (trace.implementation and (t == .local or t == .member or (t == .array and try flag(node, "identity"))))
        return error.InvalidCapabilityField;
    const allowed: []const S = switch (t) {
        .object => &.{"fields"},
        .array => &.{ "items", "minItems", "maxItems", "identity", "label", "summary" },
        .number, .integer => &.{ "min", "max", "unit", "neutral", "display" },
        .string => &.{ "enum", "labels", "display" },
        .boolean => &.{},
        .ref => &reference.fields,
        .asset => &.{"required"},
        .resource => &.{ "format", "required" },
        .local => &.{ "target", "required" },
        .member => &.{ "source", "collection", "required" },
    };
    keys: for (node.object.keys()) |key| {
        if (eq(key, "type") or eq(key, "default")) continue;
        if (eq(key, "title") or eq(key, "description")) {
            _ = try text(node, key);
            continue;
        }
        for (allowed) |name| if (eq(key, name)) continue :keys;
        _ = try trace.child(key);
        return error.UnknownSchemaProperty;
    }
    _ = try flag(node, "required");
    switch (t) {
        .object => {
            const fields = try need(node, "fields");
            if (fields != .object) return error.ExpectedFields;
            for (fields.object.keys(), fields.object.values()) |key, child| {
                const saved = try trace.child("fields");
                _ = try trace.child(key);
                if (!fieldName(key)) return error.InvalidFieldName;
                try checkNode(a, child, root, fields, depth + 1, trace);
                trace.location.* = saved;
            }
        },
        .array => {
            if (try limit(node, "minItems", 0) > try limit(node, "maxItems", std.math.maxInt(u64)))
                return error.InvalidArrayBounds;
            const items = try need(node, "items");
            const saved = try trace.child("items");
            try checkNode(a, items, root, .null, depth + 1, trace);
            trace.location.* = saved;
            const keyed = try flag(node, "identity");
            if (keyed and try kind(items) != .object) return error.ExpectedObjectRows;
            if (get(node, "label")) |label| {
                if (!keyed or try kind(try need(try need(items, "fields"), try string(label))) != .string)
                    return error.InvalidLabel;
            }
            if (get(node, "summary")) |summary| {
                if (!keyed or summary != .array or summary.array.items.len == 0 or summary.array.items.len > 4) return error.InvalidSummary;
                for (summary.array.items) |name| switch (try kind(try need(try need(items, "fields"), try string(name)))) {
                    .number, .integer, .string => {},
                    else => return error.InvalidSummary,
                };
            }
        },
        .number, .integer => {
            const min = if (get(node, "min")) |v| try number(v) else -std.math.inf(f128);
            const max = if (get(node, "max")) |v| try number(v) else std.math.inf(f128);
            if (min > max or (t == .integer and (@ceil(min) > @floor(max) or min >= 0x1p63 or max < -0x1p63)))
                return error.InvalidBounds;
            if (get(node, "unit")) |v| _ = try string(v);
            // A reset may write neutral, so it has to be a valid field value.
            if (get(node, "neutral")) |v| _ = try fill(a, node, v, false);
            if (get(node, "display")) |v| {
                try checkDisplay(v);
                // A logarithm needs both ends, on the same side of zero.
                if (get(v, "scale") != null and (t != .number or !(min > 0) or !(max < std.math.inf(f128)))) return error.InvalidLogRange;
            }
        },
        .string => {
            const options = get(node, "enum");
            if (options) |v| try choices(a, v, false);
            if (get(node, "labels")) |v| try checkLabels(options orelse return error.LabelsNeedEnum, v);
            if (get(node, "display")) |v| {
                if (options != null) return error.UnknownDisplayProperty;
                try checkTextDisplay(v);
            }
        },
        .ref => {
            if (get(node, "locate")) |mode| {
                const name = try string(mode);
                for (reference.locators) |candidate| {
                    if (eq(name, candidate)) break;
                } else return error.UnknownLocationMapping;
            }
            const formats = try need(node, "format");
            if (formats == .string) {
                if (!formatName(formats.string)) return error.InvalidFormatName;
            } else try choices(a, formats, true);
        },
        .resource => if (!formatName(try text(node, "format"))) return error.InvalidFormatName,
        .local => try checkTarget(root, siblings, try text(node, "target")),
        .member => {
            if (!fieldName(try text(node, "collection"))) return error.InvalidCollection;
            const source = try text(node, "source");
            if (root == .null and std.mem.startsWith(u8, source, "/")) {
                if (!fieldName(source[1..])) return error.InvalidMemberSource;
            } else {
                const ref = try sourceField(get(root, "fields") orelse .null, siblings, source);
                if (try kind(ref) != .ref) return error.InvalidMemberSource;
            }
        },
        .boolean, .asset => {},
    }
    // Required connections may be provided at creation. Explicit defaults
    // must already satisfy the type, ranges and required fields they contain.
    if (get(node, "default")) |value| _ = try fill(a, node, value, false);
}

pub fn check(schema: V) anyerror!void {
    try checkArgs(schema, schema);
}

pub fn checkArgs(schema: V, logic_schema: V) anyerror!void {
    var location: S = "schema";
    try checkAt(null, schema, logic_schema, &location);
}

/// Only an external editor awaiting its target can have no logic schema.
pub fn checkAt(a: ?A, schema: V, logic_schema: ?V, location: *S) anyerror!void {
    try checkRoot(a, schema, logic_schema, location, false);
}

pub fn checkImplementationAt(a: A, options: V, location: *S) anyerror!void {
    try checkRoot(a, options, options, location, true);
}

fn checkRoot(a: ?A, schema: V, logic_schema: ?V, location: *S, implementation: bool) anyerror!void {
    if (try kind(schema) != .object) return error.ExpectedObjectSchema;
    if (logic_schema) |logic| if (try kind(logic) != .object) return error.ExpectedObjectSchema;
    var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer arena.deinit();
    var path = location.*;
    const trace = Trace{ .a = arena.allocator(), .location = &path, .implementation = implementation };
    checkNode(trace.a, schema, logic_schema orelse .null, .null, 0, trace) catch |err| {
        if (a) |out| location.* = try out.dupe(u8, path);
        return err;
    };
}

fn rowKey(a: A, input: ?V) !S {
    if (input) |v| {
        const key = try string(v);
        if (!validKey(key)) return error.InvalidRowKey;
        return a.dupe(u8, key);
    }
    var random: [12]u8 = undefined;
    std.Io.Threaded.global_single_threaded.io().random(&random);
    return a.dupe(u8, &std.fmt.bytesToHex(random, .lower));
}

/// Request-local. The failed leaf records its declaration, then the callers
/// prepend their own path components on unwind. Successful validation never
/// allocates a path or needs a second pass to locate the failing value.
pub const ValueIssue = struct {
    a: A,
    node: V = .null,
    path: S = "",

    pub fn leaf(self: *ValueIssue, spec: V) void {
        if (self.node == .null) self.node = spec;
    }

    pub fn field(self: *ValueIssue, key: S) void {
        const tilde = std.mem.replaceOwned(u8, self.a, key, "~", "~0") catch return;
        const token = std.mem.replaceOwned(u8, self.a, tilde, "/", "~1") catch return;
        self.path = self.a.print("/{s}{s}", .{ token, self.path }) catch return;
    }

    pub fn item(self: *ValueIssue, value: V, keyed: bool, index: usize) void {
        const key = if (keyed) text(value, "$id") catch "" else "";
        self.path = if (validKey(key))
            self.a.print("/@{s}{s}", .{ key, self.path }) catch return
        else
            self.a.print("/{d}{s}", .{ index, self.path }) catch return;
    }
};

pub fn fill(a: A, node: V, input: ?V, row: bool) anyerror!V {
    return fillAt(a, node, input, row, null);
}

pub fn fillAt(a: A, node: V, input: ?V, row: bool, issue: ?*ValueIssue) anyerror!V {
    return fillEdit(a, node, input, row, issue, null);
}

/// Identity of a nonempty, immutable JSON container or string. The source
/// must remain pinned for the entire lifetime of a borrowed result.
pub fn sameStorage(x: V, y: V) bool {
    return switch (x) {
        .array => y == .array and x.array.items.len != 0 and x.array.items.len == y.array.items.len and x.array.items.ptr == y.array.items.ptr,
        .object => y == .object and x.object.count() != 0 and x.object.count() == y.object.count() and x.object.values().ptr == y.object.values().ptr and x.object.keys().ptr == y.object.keys().ptr,
        .string => y == .string and x.string.len != 0 and x.string.len == y.string.len and x.string.ptr == y.string.ptr,
        else => false,
    };
}

/// The previous value, when present, was normalized under this exact schema
/// at this path. Only copy-on-write edits can preserve a container identity.
/// Linked objects and cross-field constraints are still checked afterwards.
pub fn fillEdit(a: A, node: V, input: ?V, row: bool, issue: ?*ValueIssue, previous: ?V) anyerror!V {
    if (input != null and previous != null and sameStorage(input.?, previous.?)) return previous.?;
    errdefer if (issue) |i| i.leaf(node);
    const t = try kind(node);
    const value = input orelse get(node, "default");
    switch (t) {
        .object => {
            const fields = try need(node, "fields");
            if (fields != .object) return error.ExpectedFields;
            if (value) |v| {
                if (v != .object) return error.ExpectedObject;
                for (v.object.keys()) |key| {
                    if (row and eq(key, "$id")) continue;
                    if (!fields.object.contains(key)) {
                        if (issue) |i| i.field(key);
                        return error.UnknownField;
                    }
                }
            }
            var out = V{ .object = .empty };
            try out.object.ensureTotalCapacity(a, fields.object.count() + @as(usize, @intFromBool(row)));
            const obj = value orelse V.null;
            if (row) {
                errdefer if (issue) |i| i.field("$id");
                out.object.putAssumeCapacity("$id", .{ .string = try rowKey(a, get(obj, "$id")) });
            }
            for (fields.object.keys(), fields.object.values()) |key, field| {
                errdefer if (issue) |i| i.field(key);
                const child = try fillEdit(a, field, get(obj, key), false, issue, if (previous) |old| get(old, key) else null);
                out.object.putAssumeCapacity(try a.dupe(u8, key), child);
            }
            return out;
        },
        .array => {
            if (value) |v| if (v != .array) return error.ExpectedArray;
            const rows: []const V = if (value) |v| v.array.items else &.{};
            if (rows.len < try limit(node, "minItems", 0) or rows.len > try limit(node, "maxItems", std.math.maxInt(u64)))
                return error.ArrayLengthOutOfBounds;
            const items = try need(node, "items");
            const keyed = try flag(node, "identity");
            var keys: std.StringHashMapUnmanaged(void) = .empty;
            var out = try std.json.Array.initCapacity(a, rows.len);
            for (rows, 0..) |item, index| {
                const prior: ?V = if (previous) |old| (if (old == .array and old.array.items.len > index) old.array.items[index] else null) else null;
                const child = fillEdit(a, items, item, keyed, issue, prior) catch |err| {
                    if (issue) |i| i.item(item, keyed, index);
                    return err;
                };
                if (keyed and (try keys.getOrPut(a, try text(child, "$id"))).found_existing) {
                    if (issue) |i| {
                        i.field("$id");
                        i.item(item, false, index);
                    }
                    return error.DuplicateRowKey;
                }
                out.appendAssumeCapacity(child);
            }
            return .{ .array = out };
        },
        .string, .local, .member, .resource => {
            const s = if (value) |v| try string(v) else "";
            if (t == .string) {
                if (get(node, "enum")) |options| {
                    if (options != .array) return error.ExpectedChoices;
                    for (options.array.items) |option| {
                        if (eq(s, try string(option))) break;
                    } else return error.NotInEnum;
                }
            } else if (s.len == 0) {
                if (try flag(node, "required")) return error.RequiredSelection;
            } else if (t == .resource) {
                const sep = std.mem.findScalar(u8, s, '/') orelse return error.InvalidResource;
                if (!formatName(s[0..sep]) or !validKey(s[sep + 1 ..])) return error.InvalidResource;
            } else if (!validKey(s)) return error.InvalidRowKey;
            return .{ .string = try a.dupe(u8, s) };
        },
        .boolean => {
            const v = value orelse return .{ .bool = false };
            return if (v == .bool) v else error.ExpectedBoolean;
        },
        .ref, .asset => {
            const id = if (value) |v| try integer(v) else 0;
            if (id < 0 or id > max_id) return error.InvalidReferenceId;
            if (id == 0 and try flag(node, "required")) return error.RequiredReference;
            return .{ .integer = id };
        },
        .number, .integer => {
            const v = value orelse V{ .integer = 0 };
            const out = if (t == .integer) V{ .integer = try integer(v) } else v;
            const n = try number(out);
            if (get(node, "min")) |min| if (n < try number(min)) return error.BelowMinimum;
            if (get(node, "max")) |max| if (n > try number(max)) return error.AboveMaximum;
            return out;
        },
    }
}
