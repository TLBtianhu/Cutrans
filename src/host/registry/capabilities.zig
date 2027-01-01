//! Resolve a capability against the registry of this operation. Selectors
//! use package names. Titles and ordering never become dependency keys.
const std = @import("std");
const j = @import("../values.zig");
const Modules = @import("modules.zig").Modules;
const Selection = @import("../execution/bridge/leases.zig").Selection;
const V = j.V;

fn implementation(pkg: V, name: j.S) ?V {
    return j.get(j.get(pkg, "implements") orelse return null, name);
}

fn provider(args: V) !j.S {
    const name = j.get(args, "provider") orelse return "";
    return j.text(name);
}

/// Used for execution and the job's package snapshot. Avoid enumeration on
/// the hot path, including when the provider selected has no extra inputs.
pub fn select(modules: *const Modules, action: V, args: V) !?Selection {
    const cap = j.get(action, "capability") orelse return null;
    const name = try provider(args);
    if (name.len == 0) return error.MissingProvider;
    const pkg = modules.manifest(name) orelse return error.UnavailableProvider;
    if (!modules.enabled(name) or implementation(pkg, cap.string) == null) return error.UnavailableProvider;
    try modules.authoring(name);
    const contract = modules.format(cap.string) orelse return error.UnknownFormat;
    return .{ .format = cap.string, .entry = try j.str(contract, "entry"), .package = try j.str(pkg, "name") };
}

/// Materialize a private root/field map. Borrow immutable child schemas only.
fn schema(a: j.A, source: V, selector: V, extra: ?V) !V {
    var result = try j.copy(a, source);
    var fields = try j.copy(a, try j.field(source, "fields"));
    try fields.object.put(a, "provider", selector);
    if (extra) |opts| try fields.object.put(a, "options", opts);
    try result.object.put(a, "fields", fields);
    return result;
}

pub fn forCall(a: j.A, modules: *const Modules, action: V, selected: ?Selection) !V {
    const source = try j.field(action, "args");
    const choice = selected orelse return source;
    const pkg = modules.manifest(choice.package) orelse return error.UnavailableProvider;
    const imp = implementation(pkg, choice.format) orelse return error.UnavailableProvider;
    // The provider has already been selected and checked in this snapshot.
    const field = try j.obj(a, .{ .type = j.string("string") });
    return schema(a, source, field, try j.field(imp, "args"));
}

/// Both inspector controls and protocol queries use this exact enumeration.
pub fn expand(a: j.A, modules: *const Modules, action: V, args: V) !V {
    const source = try j.field(action, "args");
    const cap = j.get(action, "capability") orelse return source;
    const selected = try provider(args);
    var extra: ?V = null;
    var labels = j.empty;
    var names = std.json.Array.init(a);
    try names.append(j.string(""));
    for (try j.list(try modules.list(a))) |pkg| {
        const imp = implementation(pkg, cap.string) orelse continue;
        const name = try j.str(pkg, "name");
        if (j.eq(selected, name)) extra = try j.field(imp, "args");
        try names.append(j.string(name));
        try labels.object.put(a, name, try j.field(pkg, "title"));
    }
    if (selected.len > 0 and extra == null) return error.UnavailableProvider;
    try labels.object.put(a, "", j.string(if (names.items.len == 1) "没有可用的提供者" else "请选择"));
    const field = try j.obj(a, .{
        .type = j.string("string"),
        .title = j.string("提供者"),
        .@"enum" = V{ .array = names },
        .labels = labels,
        .default = j.string(""),
    });
    if (extra) |opts| {
        if (j.get(opts, "title") == null) {
            var labelled = try j.copy(a, opts);
            try labelled.object.put(a, "title", j.string("参数"));
            extra = labelled;
        }
    }
    return schema(a, source, field, extra);
}
