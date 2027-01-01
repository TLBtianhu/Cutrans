const std = @import("std");
const validator = @import("../validator/manifest.zig");
const native = @import("modules_runtime.zig");
const j = @import("../values.zig");
const Sha256 = std.crypto.hash.sha2.Sha256;
const Allocator = std.mem.Allocator;
const Str = []const u8;
const Value = std.json.Value;
const Map = std.json.ObjectMap;

const eq = j.eq;
const text = j.str;
pub const contains = validator.contains;
pub const validSymbol = validator.validSymbol;

pub fn bodyDigest(manifest: Str, code: Str) native.Digest {
    var h = Sha256.init(.{});
    h.update(manifest);
    h.update(&.{0});
    h.update(code);
    return h.finalResult();
}

pub const Archive = struct {
    manifest: Value,
    name: Str,
    code: Str,
    digest: native.Digest,

    pub fn parse(a: Allocator, bytes: Str) !Archive {
        // A typed []const u8 field in std.json would also accept an array of
        // integers. CTI requires exactly three string fields, no duplicates.
        const box = try std.json.parseFromSlice(Value, std.heap.c_allocator, bytes, .{});
        defer box.deinit();
        const outer = box.value;
        if (outer != .object or outer.object.count() != 3) return error.InvalidArchive;
        const raw = try text(outer, "manifest");
        const encoded = try text(outer, "bitcode");
        const expected = try text(outer, "sha256");
        const decoder = std.base64.standard.Decoder;
        const code = try a.alloc(u8, decoder.calcSizeForSlice(encoded) catch return error.InvalidBase64);
        decoder.decode(code, encoded) catch return error.InvalidBase64;
        const digest = bodyDigest(raw, code);
        if (!eq(expected, &std.fmt.bytesToHex(digest, .lower))) return error.DigestMismatch;
        const m = try std.json.parseFromSliceLeaky(Value, a, raw, .{ .allocate = .alloc_always });
        if (m != .object) return error.InvalidManifest;
        const name = try text(m, "name");
        try validator.validName(name);
        return .{ .manifest = m, .name = name, .code = code, .digest = digest };
    }
};

pub const Package = struct {
    manifest: Value,
    name: Str,
    source: native.Source,
    sha256: [64]u8,
    deps: []const Str,
    services: []const Str,
    uses: []const Str,
    links: []const Str,
    data: []const Str,
    formats: Map,
    used: []const Str,
    editors: Map,
    symbols: std.StringHashMapUnmanaged(struct {
        name: [:0]const u8,
        capability: bool,
    }) = .empty,

    pub fn init(a: Allocator, archive: Archive, location: *Str) !Package {
        const declared = try validator.Declaration.check(a, archive.manifest, location);
        return .{
            .manifest = declared.manifest,
            .name = declared.name,
            .source = .{ .digest = archive.digest, .code = archive.code, .frameworks = declared.frameworks },
            .sha256 = std.fmt.bytesToHex(archive.digest, .lower),
            .deps = declared.deps,
            .services = declared.services,
            .uses = declared.uses,
            .links = declared.links,
            .data = declared.data,
            .formats = declared.formats,
            .used = declared.used,
            .editors = declared.editors,
        };
    }

    pub fn canLink(self: *const Package) bool {
        return validator.canLink(self.manifest, self.source.code.len != 0);
    }

    pub const checkEditor = validator.checkEditor;
    pub const checkViewBindings = validator.checkViewBindings;

    // A custom mapping is implemented by the composition, including when
    // the reference sits several identity arrays below its logic root.
    fn needsLocator(node: Value) bool {
        if (j.get(node, "locate")) |mode| if (mode == .string and eq(mode.string, "custom")) return true;
        if (j.get(node, "items")) |items| return needsLocator(items);
        if (j.get(node, "fields")) |fields| {
            for (fields.object.values()) |child| if (needsLocator(child)) return true;
        }
        return false;
    }

    pub fn missingEntry(self: *const Package) ?Str {
        const m = self.manifest.object;
        if (m.contains("services") and !self.symbols.contains("ct_service")) return "ct_service";
        if (m.contains("projection") and !self.symbols.contains("ct_render")) return "ct_render";
        if (m.get("schema")) |schema| {
            if (!self.symbols.contains("ct_locate") and needsLocator(schema)) return "ct_locate";
        }
        if (m.contains("player") and !self.symbols.contains("ct_play")) return "ct_play";
        if (m.get("actions")) |actions| {
            if (actions.object.count() != 0 and !self.symbols.contains("ct_action")) return "ct_action";
        }
        if (self.editors.count() != 0 and !self.symbols.contains("ct_draw")) return "ct_draw";
        for (self.editors.values()) |editor| {
            if (editor.object.get("pointer")) |p| if (p.bool and !self.symbols.contains("ct_interact")) return "ct_interact";
        }
        return null;
    }

    /// The caller's registry determines the version of the contract. Keep
    /// only the inspected ABI on this package shared by several registries.
    pub fn checkEntries(self: *const Package, owners: anytype, location: *Str) !void {
        const implementations = self.manifest.object.get("implements") orelse return;
        for (implementations.object.keys()) |fmt| {
            location.* = fmt;
            const spec = self.formats.get(fmt) orelse blk: {
                const owner = owners.get(fmt) orelse {
                    if (self.source.code.len == 0) return error.MissingSymbol;
                    continue; // The format package has yet to arrive.
                };
                break :blk owner.pkg.formats.get(fmt).?;
            };
            const entry = spec.object.get("entry") orelse return error.MissingCapabilityEntry;
            location.* = entry.string;
            const symbol = self.symbols.get(entry.string) orelse return error.MissingSymbol;
            if (!symbol.capability) return error.InvalidCapabilitySignature;
        }
    }
};

pub const checkBindings = validator.checkBindings;
