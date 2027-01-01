//! Standalone SDK frontend. Reads a set of public declarations on stdin.
//! A missing declaration is not a failed check of a known declaration.
const std = @import("std");
const validator = @import("manifest.zig");
const j = @import("values.zig");
const S = j.S;
const Input = struct { manifest: j.V, code: bool };
const Missing = struct { package: S, dependency: S };
const Entry = struct {
    pkg: validator.Declaration,
    code: bool,
    state: enum { new, active, done } = .new,
};

const Graph = struct {
    a: j.A,
    entries: std.StringArrayHashMapUnmanaged(*Entry) = .empty,
    owners: std.StringHashMapUnmanaged(*Entry) = .empty,
    missing: std.ArrayList(Missing) = .empty,
    name: S = "",
    location: S = "plugin.json",

    fn add(self: *Graph, item: Input) !void {
        self.name = j.str(item.manifest, "name") catch "?";
        const parsed = try validator.Declaration.check(self.a, item.manifest, &self.location);
        self.location = "name";
        if (self.entries.contains(parsed.name)) return error.DuplicatePackage;
        const entry = try self.a.create(Entry);
        entry.* = .{ .pkg = parsed, .code = item.code };
        try self.entries.put(self.a, parsed.name, entry);
        for (parsed.formats.keys()) |fmt| {
            if (self.owners.get(fmt)) |owner| {
                self.location = try self.a.print("formats.{s} ({s})", .{ fmt, owner.pkg.name });
                return error.DuplicateFormat;
            }
            try self.owners.put(self.a, fmt, entry);
        }
    }

    fn visit(self: *Graph, entry: *Entry) anyerror!void {
        if (entry.state == .done) return;
        const pkg = &entry.pkg;
        self.name = pkg.name;
        self.location = "requires";
        if (entry.state == .active) return error.DependencyCycle;
        entry.state = .active;
        var incomplete = false;
        for (pkg.deps) |name| {
            const child = self.entries.get(name) orelse {
                incomplete = true;
                try self.missing.append(self.a, .{ .package = pkg.name, .dependency = name });
                continue;
            };
            if (validator.contains(pkg.links, name) and !validator.canLink(child.pkg.manifest, child.code)) {
                self.location = try self.a.print("link ({s})", .{name});
                return error.NotLinkLibrary;
            }
            try self.visit(child);
            self.name = pkg.name;
        }
        try validator.checkBindings(pkg, self.owners, incomplete, &self.location);
        try validator.checkViewBindings(self.a, pkg, self.entries, &self.location);
        for (pkg.editors.keys(), pkg.editors.values()) |key, editor| {
            const target = try j.str(editor, "target");
            if (j.eq(target, pkg.name)) continue;
            const declared = self.entries.get(target) orelse continue;
            var path: S = "schema";
            validator.checkEditor(self.a, editor, declared.pkg.manifest, &path) catch |err| {
                self.location = try self.a.print("editors.{s}.{s} → {s}", .{ key, path, target });
                return err;
            };
        }
        entry.state = .done;
    }

    fn check(self: *Graph, data: S) !void {
        const items = try std.json.parseFromSliceLeaky([]Input, self.a, data, .{});
        if (items.len == 0) return error.MissingManifest;
        for (items) |item| try self.add(item);
        for (self.entries.values()) |entry| try self.visit(entry);
    }
};

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    var buffer: [4096]u8 = undefined;
    var reader = std.Io.File.stdin().readerStreaming(init.io, &buffer);
    const data = try reader.interface.allocRemaining(a, .unlimited);
    var graph = Graph{ .a = a };
    const out = std.Io.File.stdout();
    graph.check(data) catch |err| {
        return out.writeStreamingAll(init.io, try std.json.Stringify.valueAlloc(a, .{
            .name = graph.name,
            .location = graph.location,
            .err = @errorName(err),
        }, .{}));
    };
    try out.writeStreamingAll(init.io, try std.json.Stringify.valueAlloc(a, .{ .missing = graph.missing.items }, .{}));
}
