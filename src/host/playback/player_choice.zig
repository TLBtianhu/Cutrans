//! Presentation is a property of a playback session. No choice here changes
//! the projection, the stored package graph, or another observer's view.
const std = @import("std");
const j = @import("../values.zig");
const Modules = @import("../registry/modules.zig").Modules;
const A = j.A;
const V = j.V;
const S = j.S;

pub fn audible(present: S) bool {
    return j.eq(present, "audio") or j.eq(present, "av");
}

pub const Choice = union(enum) {
    none,
    native,
    player: S,
    ambiguous,
};

pub const Options = struct {
    // All ready players, including image and value views, in the input order.
    views: []const V,
    sound: Choice,

    pub fn names(self: Options, a: A) !S {
        var names_list: std.ArrayList(S) = .empty;
        for (self.views) |manifest| {
            if (audible(try j.str(try j.field(manifest, "player"), "as")))
                try names_list.append(a, try j.str(manifest, "name"));
        }
        return std.mem.join(a, "、", names_list.items);
    }
};

/// The package list is sorted for display only. No lexical or installation
/// order may silently break ties between third-party audio players.
pub fn options(a: A, modules: *Modules, package: S, format: S, present: S, manifests: []const V) !Options {
    var views: std.ArrayList(V) = .empty;
    var own: ?S = null;
    var sound: Choice = .none;
    var probe = modules.*;
    probe.a = a;
    for (manifests) |manifest| {
        const spec = j.get(manifest, "player") orelse continue;
        if (!j.eq(try j.str(spec, "for"), format)) continue;
        const name = try j.str(manifest, "name");
        if (!modules.enabled(name)) continue;
        probe.require(name) catch |err| {
            if (err == error.OutOfMemory) return err;
            continue;
        };
        try views.append(a, manifest);
        if (!audible(try j.str(spec, "as"))) continue;
        if (j.eq(name, package)) own = name;
        sound = if (sound == .none) .{ .player = name } else .ambiguous;
    }
    if (audible(present)) sound = .native else if (own) |name| {
        sound = .{ .player = name };
    }
    return .{ .views = views.items, .sound = sound };
}

/// Returns a borrowed installed package name or "" for native PCM. A request
/// allocator, when supplied, can also carry the candidate list to MCP.
pub fn select(report: ?A, modules: *Modules, snapshot: V, id: i64, requested: ?S) !S {
    var scratch = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    defer scratch.deinit();
    const a = report orelse scratch.allocator();
    const package = try j.str(try j.comp(a, snapshot, id), "plugin");
    const producer = modules.manifest(package) orelse return error.MissingPackage;
    const format = try j.str(producer, "projection");
    if (requested) |name| {
        if (name.len == 0) return error.MissingPlayer;
        try modules.authoring(name);
        try modules.require(name);
        const provider = modules.manifest(name) orelse return error.MissingPackage;
        const player = j.get(provider, "player") orelse return error.MissingPlayer;
        if (!j.eq(try j.str(player, "for"), format)) return error.PlayerFormatMismatch;
        if (!audible(try j.str(player, "as"))) return error.NoAudio;
        return name;
    }
    const spec = modules.format(format) orelse return error.MissingFormat;
    const present = j.str(spec, "present") catch "opaque";
    if (audible(present)) return "";
    const candidates = try options(a, modules, package, format, present, try j.list(try modules.list(a)));
    switch (candidates.sound) {
        .native => return "",
        .player => |name| return name,
        .none => {
            if (report != null) modules.diagnostic = try a.print("格式 {s} 没有可用的音频播放器", .{format});
            return error.NoAudio;
        },
        .ambiguous => {
            if (report != null) modules.diagnostic = try a.print("格式 {s} 有多个音频播放器，请用 player 指定其中一个。可选 {s}", .{ format, try candidates.names(a) });
            return error.AmbiguousPlayer;
        },
    }
}
