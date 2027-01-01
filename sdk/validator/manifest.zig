const std = @import("std");
const schema = @import("schema.zig");
const ui = @import("ui_schema.zig");
const j = @import("values.zig");
const Allocator = std.mem.Allocator;
const Str = []const u8;
const Value = std.json.Value;
const Map = std.json.ObjectMap;

const eq = j.eq;
const string = j.text;
const text = j.str;

pub fn contains(values: []const Str, name: Str) bool {
    for (values) |v| if (eq(v, name)) return true;
    return false;
}

fn fields(obj: Value, allowed: []const Str) !void {
    if (obj != .object) return error.ExpectedObject;
    for (obj.object.keys()) |key| if (!contains(allowed, key)) return error.UnknownManifestKey;
}

fn flag(obj: Value, key: Str) !bool {
    const v = obj.object.get(key) orelse return false;
    return if (v == .bool) v.bool else error.ExpectedBoolean;
}

fn map(obj: Value, key: Str) !Map {
    const v = obj.object.get(key) orelse return .empty;
    return if (v == .object) v.object else error.ExpectedObject;
}

fn title(obj: Value) !void {
    if (std.mem.trim(u8, try text(obj, "title"), &std.ascii.whitespace).len == 0) return error.EmptyTitle;
    if (obj.object.get("description")) |desc| _ = try string(desc);
}

/// What a package is about, not which drawing to use. Each desktop maps
/// these words to its own symbols.
pub const icons = [_]Str{
    "image", "film",    "sound",  "voice", "music",  "keys",  "mixer",  "layers",  "brush",  "shape",
    "cube",  "caption", "figure", "cut",   "effect", "spark", "motion", "extract", "number", "document",
};

pub fn validName(s: Str) !void {
    if (!schema.formatName(s)) return error.InvalidName;
}

/// Exported C symbols can start with an underscore. Package and format
/// names, in contrast, may include dots and hyphens.
pub fn validSymbol(s: Str) bool {
    if (s.len == 0 or (!std.ascii.isAlphabetic(s[0]) and s[0] != '_')) return false;
    for (s[1..]) |ch| if (!std.ascii.isAlphanumeric(ch) and ch != '_') return false;
    return true;
}

fn names(a: Allocator, obj: Value, key: Str) ![]const Str {
    return namesAt(a, obj, key, null);
}

fn namesAt(a: Allocator, obj: Value, key: Str, location: ?*Str) ![]const Str {
    const list = obj.object.get(key) orelse return &.{};
    if (list != .array) return error.ExpectedNameList;
    const result = try a.alloc(Str, list.array.items.len);
    for (list.array.items, 0..) |item, i| {
        errdefer if (location) |path| {
            path.* = a.print("{s}[{d}]", .{ key, i }) catch key;
        };
        result[i] = try string(item);
        try validName(result[i]);
        if (contains(result[0..i], result[i])) return error.DuplicateName;
    }
    return result;
}

const presentations: []const Str = &.{ "value", "bytes", "image", "audio", "av" };

// Called after checking the schema. View and request parameters must not
// introduce any references into the composition's dependency graph.
fn collect(a: Allocator, node: Value, used: ?*std.ArrayList(Str), request: bool) anyerror!void {
    const kind = try text(node, "type");
    if (request and (eq(kind, "local") or eq(kind, "member") or try flag(node, "identity")))
        return error.InvalidRequestField;
    if (used == null and (eq(kind, "local") or eq(kind, "member")) and try flag(node, "required"))
        return error.RequiredViewSelection;
    if (eq(kind, "ref") or eq(kind, "resource")) {
        const list = used orelse return error.ReferenceInView;
        const formats = node.object.get("format").?;
        if (formats == .array) {
            for (formats.array.items) |fmt| try list.append(a, fmt.string);
        } else try list.append(a, formats.string);
    } else if (eq(kind, "asset") and used == null) return error.ReferenceInView;
    if (node.object.get("items")) |items| try collect(a, items, used, request);
    for ((try map(node, "fields")).values()) |v| try collect(a, v, used, request);
}

fn fieldName(s: Str) !void {
    if (s.len == 0 or !std.ascii.isAlphabetic(s[0])) return error.InvalidFieldName;
    for (s[1..]) |ch| if (!std.ascii.isAlphanumeric(ch) and ch != '_') return error.InvalidFieldName;
}

pub const ViewTypeName = struct { provider: Str, key: Str };

/// The provider is explicit. A local type name never selects an arbitrary
/// package by installation order.
pub fn viewTypeName(value: Str) !ViewTypeName {
    const cut = std.mem.findScalar(u8, value, '/') orelse return error.InvalidViewType;
    const result = ViewTypeName{ .provider = value[0..cut], .key = value[cut + 1 ..] };
    if (!schema.formatName(result.provider) or !schema.formatName(result.key))
        return error.InvalidViewType;
    return result;
}

fn checkViewTypes(a: Allocator, m: Value, location: *Str) !void {
    location.* = "viewTypes";
    const types = try map(m, "viewTypes");
    for (types.keys(), types.values()) |key, spec| {
        location.* = try a.print("viewTypes.{s}", .{key});
        try validName(key);
        try schema.checkAt(a, spec, spec, location);
        // Like a request, state has no affinity to one composition's rows,
        // references or assets. A new instance must be constructible.
        collect(a, spec, null, true) catch |err| switch (err) {
            error.InvalidRequestField, error.ReferenceInView => return error.InvalidViewTypeField,
            else => return err,
        };
        _ = try schema.fill(a, spec, null, false);
    }
}

fn checkEditorBindings(a: Allocator, owner: Str, deps: []const Str, key: Str, editor: Value, location: *Str) !void {
    if (!editor.object.contains("bindings")) return;
    location.* = try a.print("editors.{s}.bindings", .{key});
    const bindings = try map(editor, "bindings");
    const private = try map(try j.field(editor, "schema"), "fields");
    var instances: std.StringHashMapUnmanaged(void) = .empty;
    defer instances.deinit(a);
    for (bindings.keys(), bindings.values()) |name, binding| {
        location.* = try a.print("editors.{s}.bindings.{s}", .{ key, name });
        try fieldName(name);
        if (private.contains(name)) return error.DuplicateViewField;
        try fields(binding, &.{ "type", "instance" });
        const id = try viewTypeName(try text(binding, "type"));
        if (!eq(id.provider, owner) and !contains(deps, id.provider))
            return error.UndeclaredViewTypeDependency;
        const instance = try text(binding, "instance");
        try validName(instance);
        if ((try instances.getOrPut(a, instance)).found_existing) return error.DuplicateViewInstance;
    }
}

/// Monitoring is a fixed capability of ct_draw. Layout hints may instead
/// select a constant using one of the editor's private view fields.
fn checkEditorPresentation(a: Allocator, key: Str, editor: Value, location: *Str) !void {
    if (!editor.object.contains("presentation")) return;
    const base = try a.print("editors.{s}.presentation", .{key});
    location.* = base;
    const hints = try map(editor, "presentation");
    const private = try map(try j.field(editor, "schema"), "fields");
    for (hints.keys(), hints.values()) |name, hint| {
        location.* = try a.print("{s}.{s}", .{ base, name });
        if (eq(name, "monitor")) {
            if (hint != .bool) return error.ExpectedBoolean;
            if (hint.bool and !contains(&.{ "audio", "av" }, try text(editor, "as"))) return error.InvalidMonitorPresentation;
            continue;
        }
        if (j.get(hint, "field") == null and j.get(hint, "cases") == null) {
            if (eq(name, "transport") and hint != .bool) return error.ExpectedBoolean;
            continue;
        }
        try fields(hint, &.{ "field", "cases" });
        location.* = try a.print("{s}.{s}.field", .{ base, name });
        const spec = private.get(try text(hint, "field")) orelse return error.UnknownPresentationField;
        const kind = try text(spec, "type");
        const boolean = eq(kind, "boolean");
        if (!boolean and (!eq(kind, "string") or !spec.object.contains("enum"))) return error.InvalidPresentationField;
        _ = try schema.fill(a, spec, null, false);
        location.* = try a.print("{s}.{s}.cases", .{ base, name });
        const cases = try map(hint, "cases");
        if (boolean) {
            if (cases.count() != 2 or !cases.contains("true") or !cases.contains("false")) return error.InvalidPresentationCases;
        } else {
            const choices = try j.list(try j.field(spec, "enum"));
            if (cases.count() != choices.len) return error.InvalidPresentationCases;
            for (choices) |choice| if (!cases.contains(try string(choice))) return error.InvalidPresentationCases;
        }
        if (eq(name, "transport")) {
            for (cases.keys(), cases.values()) |choice, value| {
                if (value == .bool) continue;
                location.* = try a.print("{s}.{s}.cases.{s}", .{ base, name, choice });
                return error.ExpectedBoolean;
            }
        }
    }
}

/// The SDK can check a package before all --lib arguments are supplied.
/// Once the named provider is present, a missing type is an error even if
/// some other dependency is still absent.
pub fn checkViewBindings(a: Allocator, pkg: anytype, packages: anytype, location: *Str) !void {
    for (pkg.editors.keys(), pkg.editors.values()) |key, editor| {
        const bindings = try map(editor, "bindings");
        for (bindings.keys(), bindings.values()) |field, binding| {
            const type_name = try text(binding, "type");
            const id = try viewTypeName(type_name);
            const provider = packages.get(id.provider) orelse continue;
            if (!(try map(provider.pkg.manifest, "viewTypes")).contains(id.key)) {
                location.* = try a.print("editors.{s}.bindings.{s}.type → {s}", .{ key, field, type_name });
                return error.UnknownViewType;
            }
        }
    }
}

fn publicField(name: Str, kind: Str) !void {
    try fieldName(name);
    if (eq(name, "name") or eq(name, "parent") or
        !contains(&.{ "string", "integer", "number", "boolean" }, kind)) return error.InvalidCollectionField;
}

fn hasSignal(spec: Value) bool {
    if (!eq(text(spec, "present") catch return false, "av")) return false;
    const request = j.get(spec, "request") orelse return false;
    return j.get(j.get(request, "fields") orelse return false, "signal") != null;
}

/// Only a declared AV request with all three choices can be split safely.
/// Generic callers omit the selector and must still get the full projection.
pub fn supportsSignal(spec: Value) bool {
    if (!hasSignal(spec)) return false;
    const request = j.get(spec, "request").?;
    const selector = j.get(j.get(request, "fields").?, "signal").?;
    if (!eq(text(request, "type") catch return false, "object") or
        !eq(text(selector, "type") catch return false, "string") or
        !eq(text(selector, "default") catch return false, "both")) return false;
    if (j.get(request, "default")) |defaults| {
        if (defaults != .object) return false;
        if (j.get(defaults, "signal")) |v| {
            if (!eq(string(v) catch return false, "both")) return false;
        }
    }
    const choices = j.list(j.get(selector, "enum") orelse return false) catch return false;
    if (choices.len != 3) return false;
    for ([_]Str{ "audio", "image", "both" }) |value| {
        for (choices) |choice| {
            if (eq(string(choice) catch return false, value)) break;
        } else return false;
    }
    return true;
}

pub const layoutFields = [_]Str{ "width", "height", "rate", "frames" };

/// Native output needs these fields. Other formats may opt in individually.
pub fn needsLayoutField(as: Str, key: Str) bool {
    return eq(as, "av") or if (eq(key, "width") or eq(key, "height")) eq(as, "image") else eq(as, "audio");
}

pub fn requestSize(value: Value) !i64 {
    const n = try j.number(value);
    if (n <= 0 or n > std.math.maxInt(i32)) return error.InvalidRequestSize;
    return n;
}

pub fn checkArea(request: Value) !void {
    const width = j.get(request, "width") orelse return;
    const height = j.get(request, "height") orelse return;
    if (try requestSize(width) * try requestSize(height) > std.math.maxInt(i32) / 4) return error.InvalidRequestSize;
}

fn checkFormats(a: Allocator, formats: Map, location: *Str) !void {
    for (formats.keys(), formats.values()) |name, spec| {
        const base = try a.print("formats.{s}", .{name});
        location.* = base;
        try validName(name);
        try fields(spec, &.{ "present", "collections", "request", "entry" });
        if (spec.object.get("entry")) |entry| {
            location.* = try a.print("{s}.entry", .{base});
            if (!validSymbol(try string(entry))) return error.InvalidSymbol;
            location.* = base;
        }
        if (spec.object.get("present")) |p| {
            const as = try string(p);
            if (!eq(as, "opaque") and !contains(presentations, as)) return error.InvalidPresentation;
        }
        var args: Map = .empty;
        if (spec.object.get("request")) |request| {
            if (hasSignal(spec) and !supportsSignal(spec)) {
                location.* = try a.print("{s}.request.fields.signal", .{base});
                return error.InvalidSignalSelector;
            }
            location.* = try a.print("{s}.request", .{base});
            try schema.checkAt(a, request, request, location);
            try collect(a, request, null, true);
            args = try map(request, "fields");
            for ([_]Str{ "scale", "position" }) |reserved| {
                if (!args.contains(reserved)) continue;
                location.* = try a.print("{s}.request.fields.{s}", .{ base, reserved });
                return error.ReservedRequestField;
            }
        }
        const as = text(spec, "present") catch "opaque";
        for (layoutFields) |key| {
            const field = args.get(key);
            if (field == null and !needsLayoutField(as, key)) continue;
            location.* = try a.print("{s}.request.fields.{s}", .{ base, key });
            const declaration = field orelse return error.MissingRequestSize;
            if (!eq(try text(declaration, "type"), "integer")) return error.InvalidRequestSize;
            _ = try requestSize(j.get(declaration, "default") orelse return error.InvalidRequestSize);
        }
        if (spec.object.get("request")) |request| {
            location.* = try a.print("{s}.request", .{base});
            try checkArea(try schema.fill(a, request, Value{ .object = .empty }, false));
        }
        location.* = base;
        const collections = try map(spec, "collections");
        for (collections.keys(), collections.values()) |key, collection| {
            try fieldName(key);
            try fields(collection, &.{ "title", "description", "fields", "hierarchy" });
            try title(collection);
            _ = try flag(collection, "hierarchy");
            const declared = try map(collection, "fields");
            for (declared.keys(), declared.values()) |key_name, field| {
                try fields(field, &.{ "title", "description", "type" });
                try publicField(key_name, try text(field, "type"));
            }
        }
    }
}

fn checkImplementations(a: Allocator, m: Value, used: *std.ArrayList(Str), location: *Str) !void {
    location.* = "implements";
    const implementations = try map(m, "implements");
    for (implementations.keys(), implementations.values()) |fmt, implementation| {
        location.* = try a.print("implements.{s}", .{fmt});
        try validName(fmt);
        try used.append(a, fmt);
        try fields(implementation, &.{"args"});
        location.* = try a.print("implements.{s}.args", .{fmt});
        const args = implementation.object.get("args") orelse return error.MissingArgs;
        // Options have no access to the caller's logic schema. They can
        // still refer to public formats owned by the implementation's deps.
        try schema.checkImplementationAt(a, args, location);
        try collect(a, args, used, false);
    }
}

/// File paths are portable, relative to the provider's files directory.
fn exportPath(path: Str) !void {
    if (std.mem.findAny(u8, path, "\\\x00") != null) return error.InvalidExportPath;
    var parts = std.mem.splitScalar(u8, path, '/');
    while (parts.next()) |part| {
        if (part.len == 0 or eq(part, ".") or eq(part, "..")) return error.InvalidExportPath;
    }
}

fn checkExports(a: Allocator, exports: Map, used: *std.ArrayList(Str), location: *Str) !void {
    for (exports.keys(), exports.values()) |key, item| {
        const base = try a.print("exports.{s}", .{key});
        location.* = base;
        if (!schema.validKey(key)) return error.InvalidResourceKey;
        try fields(item, &.{ "format", "title", "path", "avatar", "preview", "description" });
        try title(item);
        location.* = try a.print("{s}.format", .{base});
        const fmt = try text(item, "format");
        try validName(fmt);
        try used.append(a, fmt);
        for ([_]Str{ "path", "avatar", "preview" }) |file| {
            if (!eq(file, "path") and !item.object.contains(file)) continue;
            location.* = try a.print("{s}.{s}", .{ base, file });
            try exportPath(try text(item, file));
        }
    }
}

// Until the format owner arrives only the producer side is known. Once it
// arrives, check exact agreement for every collection and public scalar.
pub fn checkPublish(m: Value, spec: ?Value) !void {
    const publish = try map(m, "publish");
    const collections: Map = if (spec) |s| try map(s, "collections") else .empty;
    if (spec != null and collections.count() != publish.count()) return error.CollectionMismatch;
    for (publish.keys(), publish.values()) |key, mapping| {
        try fieldName(key);
        const definition = collections.get(key);
        if (spec != null and definition == null) return error.CollectionMismatch;
        // A forwarded catalog preserves the entire public contract. It
        // cannot redefine a field, a parent, or the name of the collection.
        if (j.get(mapping, "source")) |source| {
            if (mapping.object.count() != 1) return error.InvalidPublish;
            const path = try string(source);
            if (path.len < 2 or path[0] != '/' or !schema.fieldName(path[1..])) return error.InvalidPublish;
            const ref = (try map(try j.field(m, "schema"), "fields")).get(path[1..]) orelse return error.InvalidPublish;
            if (!eq(try text(ref, "type"), "ref") or !try flag(ref, "required")) return error.InvalidPublish;
            const format = try j.field(ref, "format");
            if (format != .string or !eq(format.string, try text(m, "projection"))) return error.InvalidPublish;
            continue;
        }
        try fields(mapping, &.{ "path", "parent", "fields" });
        const path = try text(mapping, "path");
        if (path.len < 2 or path[0] != '/') return error.InvalidPublish;
        const array = (try map(try j.field(m, "schema"), "fields")).get(path[1..]) orelse return error.InvalidPublish;
        if (!try flag(array, "identity")) return error.InvalidPublish;
        const row = try map(try j.field(array, "items"), "fields");
        const parent = mapping.object.get("parent");
        if (parent) |p| {
            const field = row.get(try string(p)) orelse return error.InvalidParent;
            if (!eq(try text(field, "type"), "local") or !eq(try text(field, "target"), path) or
                try flag(field, "required")) return error.InvalidParent;
        }
        const sources = try map(mapping, "fields");
        var declared: Map = .empty;
        if (definition) |collection| {
            declared = try map(collection, "fields");
            if ((try flag(collection, "hierarchy")) != (parent != null) or declared.count() != sources.count())
                return error.CollectionMismatch;
        }
        for (sources.keys(), sources.values()) |name, source| {
            const field = row.get(try string(source)) orelse return error.InvalidPublish;
            const kind = try text(field, "type");
            try publicField(name, kind);
            if (spec != null) {
                const public = declared.get(name) orelse return error.CollectionMismatch;
                if (!eq(kind, try text(public, "type"))) return error.CollectionMismatch;
            }
        }
    }
}

/// Result borrows the parsed manifest. No plugin code or application state
/// is needed to check a declaration.
pub const Declaration = struct {
    manifest: Value,
    name: Str,
    /// Only deps participates in the package graph. Services provided by
    /// this package are internal to it and never listed in uses.
    services: []const Str,
    uses: []const Str,
    deps: []const Str,
    links: []const Str,
    /// Packages whose files it may open. They hold no code and may be absent.
    data: []const Str,
    frameworks: []const Str,
    formats: Map,
    used: []const Str,
    editors: Map,

    pub fn check(a: Allocator, m: Value, location: *Str) !Declaration {
        location.* = "plugin.json";
        try fields(m, &.{ "abi", "name", "title", "description", "icon", "requires", "link", "data", "frameworks", "formats", "implements", "projection", "schema", "player", "actions", "editors", "publish", "exports", "ui", "services", "uses", "viewTypes", "presentation" });
        location.* = "name";
        const name = try text(m, "name");
        try validName(name);
        location.* = "abi";
        const abi = m.object.get("abi") orelse return error.WrongAbi;
        if (abi != .integer or abi.integer != 49) return error.WrongAbi;
        location.* = "title/description";
        try title(m);
        location.* = "icon";
        if (m.object.get("icon")) |v| if (!contains(&icons, try string(v))) return error.UnknownIcon;
        // A workspace GUI interprets these optional hints, never the validator.
        location.* = "presentation";
        _ = try map(m, "presentation");
        location.* = "services";
        const services = try namesAt(a, m, "services", location);
        if (m.object.contains("services") and services.len == 0) return error.EmptyServices;
        location.* = "uses";
        const uses = try namesAt(a, m, "uses", location);
        if (m.object.contains("uses") and uses.len == 0) return error.EmptyUses;
        if (uses.len != 0 and services.len == 0) return error.UsesWithoutServices;
        for (uses, 0..) |service, i| {
            if (contains(services, service)) {
                location.* = try a.print("uses[{d}] ({s})", .{ i, service });
                return error.SelfServiceDependency;
            }
        }
        location.* = "requires";
        const deps = try names(a, m, "requires");
        if (contains(deps, name)) return error.SelfDependency;
        location.* = "link";
        const links = try names(a, m, "link");
        for (links) |lib| if (!contains(deps, lib)) return error.UndeclaredLink;
        location.* = "data";
        const data = try names(a, m, "data");
        for (data) |one| if (eq(one, name) or contains(deps, one)) return error.DuplicateName;
        location.* = "formats";
        const formats = try map(m, "formats");
        try checkFormats(a, formats, location);
        try checkViewTypes(a, m, location);
        var used: std.ArrayList(Str) = .empty;
        try checkImplementations(a, m, &used, location);
        location.* = "exports";
        try checkExports(a, try map(m, "exports"), &used, location);
        const logic = m.object.get("schema");
        location.* = "schema";
        if (logic) |s| {
            location.* = "projection";
            const projection = try text(m, "projection");
            try validName(projection);
            try used.append(a, projection);
            location.* = "schema";
            try schema.checkAt(a, s, s, location);
            try collect(a, s, &used, false);
            location.* = "publish";
            try checkPublish(m, null);
        } else if (m.object.contains("projection") or m.object.contains("publish")) return error.MissingSchema;
        if (m.object.get("player")) |player| {
            location.* = "player";
            try fields(player, &.{ "for", "as" });
            const fmt = try text(player, "for");
            try validName(fmt);
            try used.append(a, fmt);
            if (!contains(presentations, try text(player, "as"))) return error.InvalidPresentation;
        }
        location.* = "actions";
        const actions = try map(m, "actions");
        for (actions.keys(), actions.values()) |key, action| {
            location.* = try a.print("actions.{s}", .{key});
            try validName(key);
            try fields(action, &.{ "title", "description", "args", "background", "output", "capability" });
            try title(action);
            const background = try flag(action, "background");
            if (try flag(action, "output") and !background) return error.OutputRequiresBackground;
            const args = action.object.get("args") orelse return error.MissingArgs;
            location.* = try a.print("actions.{s}.args", .{key});
            try schema.checkAt(a, args, logic orelse return error.MissingSchema, location);
            try collect(a, args, &used, false);
            if (action.object.get("capability")) |capability| {
                location.* = try a.print("actions.{s}.capability", .{key});
                const fmt = try string(capability);
                try validName(fmt);
                try used.append(a, fmt);
                const declared = try map(args, "fields");
                for ([_]Str{ "provider", "options" }) |reserved| {
                    if (!declared.contains(reserved)) continue;
                    location.* = try a.print("actions.{s}.args.fields.{s}", .{ key, reserved });
                    return error.ReservedCapabilityField;
                }
            }
        }
        location.* = "editors";
        const editors = try map(m, "editors");
        for (editors.keys(), editors.values()) |key, editor| {
            location.* = try a.print("editors.{s}", .{key});
            try validName(key);
            try fields(editor, &.{ "title", "description", "target", "as", "schema", "pointer", "slot", "embeddedOnly", "primary", "tools", "focus", "bindings", "presentation" });
            try title(editor);
            _ = try flag(editor, "pointer");
            _ = try flag(editor, "primary");
            const embedded_only = try flag(editor, "embeddedOnly");
            if (editor.object.get("slot")) |slot| {
                location.* = try a.print("editors.{s}.slot", .{key});
                try validName(try string(slot));
            }
            location.* = try a.print("editors.{s}.as", .{key});
            if (!contains(&.{ "image", "audio", "av" }, try text(editor, "as"))) return error.InvalidPresentation;
            location.* = try a.print("editors.{s}.target", .{key});
            const target = try text(editor, "target");
            if (!eq(name, target) and !contains(deps, target)) return error.UndeclaredEditorTarget;
            if (embedded_only and !eq(name, target) and !editor.object.contains("slot")) {
                location.* = try a.print("editors.{s}.slot", .{key});
                return error.MissingEditorSlot;
            }
            location.* = try a.print("editors.{s}.schema", .{key});
            const view = editor.object.get("schema") orelse return error.MissingSchema;
            const own = eq(name, target);
            if (own and logic == null) return error.InvalidEditorTarget;
            try schema.checkAt(a, view, if (own) logic else null, location);
            try collect(a, view, null, false);
            try checkEditorBindings(a, name, deps, key, editor, location);
            try checkEditorPresentation(a, key, editor, location);
            // Only a view can opt in to an initial selection. This never
            // provides write access to the producing composition.
            if (editor.object.get("focus")) |focus| {
                location.* = try a.print("editors.{s}.focus", .{key});
                const row = (try map(view, "fields")).get(try string(focus)) orelse return error.UnknownFocus;
                if (!eq(try text(row, "type"), "local")) return error.InvalidFocus;
                const path = try text(row, "target");
                if (path.len < 2 or path[0] != '/' or std.mem.findScalar(u8, path[1..], '/') != null) return error.InvalidFocus;
            }
            // Which view settings sit directly above the picture, in order.
            location.* = try a.print("editors.{s}.tools", .{key});
            for (try names(a, editor, "tools")) |tool| {
                if (!(try map(view, "fields")).contains(tool)) return error.UnknownTool;
            }
        }
        try ui.check(a, m, location);
        location.* = "frameworks";
        return .{
            .manifest = m,
            .name = name,
            .frameworks = try names(a, m, "frameworks"),
            .services = services,
            .uses = uses,
            .deps = deps,
            .links = links,
            .data = data,
            .formats = formats,
            .used = used.items,
            .editors = editors,
        };
    }
};

pub fn canLink(m: Value, has_code: bool) bool {
    const editors = j.get(m, "editors") orelse Value{ .object = .empty };
    const implementations = j.get(m, "implements") orelse Value{ .object = .empty };
    return has_code and !m.object.contains("services") and !m.object.contains("schema") and !m.object.contains("player") and
        editors.object.count() == 0 and implementations.object.count() == 0;
}

pub fn checkEditor(a: Allocator, editor: Value, target: Value, location: *Str) !void {
    const logic = j.get(target, "schema") orelse return error.InvalidEditorTarget;
    const view = try j.field(editor, "schema");
    try schema.checkAt(a, view, logic, location);
}

fn checkCapability(owners: anytype, fmt: Str, location: *Str) !void {
    // The ordinary format pass checks visibility and direct dependencies.
    const owner = owners.get(fmt) orelse return;
    if (j.get(owner.pkg.formats.get(fmt).?, "entry") == null) {
        location.* = fmt;
        return error.MissingCapabilityEntry;
    }
}

/// A direct dependency can supply a format that is not visible yet. Once
/// available, its owner and public collection mappings must match exactly.
pub fn checkBindings(pkg: anytype, owners: anytype, incomplete: bool, location: *Str) !void {
    for (pkg.used) |fmt| {
        const owner = owners.get(fmt) orelse {
            if (incomplete) continue;
            location.* = fmt;
            return error.UnknownFormat;
        };
        const name = owner.pkg.name;
        if (!eq(name, pkg.name) and !contains(pkg.deps, name)) {
            location.* = name;
            return error.UndeclaredFormatDependency;
        }
    }
    for ((try map(pkg.manifest, "implements")).keys()) |fmt| try checkCapability(owners, fmt, location);
    for ((try map(pkg.manifest, "actions")).values()) |action| {
        if (action.object.get("capability")) |fmt| try checkCapability(owners, fmt.string, location);
    }
    if (pkg.manifest.object.get("projection")) |projection| {
        if (owners.get(projection.string)) |owner| {
            location.* = "publish";
            try checkPublish(pkg.manifest, owner.pkg.formats.get(projection.string));
        }
    }
}
