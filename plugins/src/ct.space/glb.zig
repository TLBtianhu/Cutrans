//! glTF 2.0, one unindexed primitive per nonempty model. World-space
//! positions and flat normals share a 24-byte little-endian stride.
const std = @import("std");
const ct = @import("cutrans");
const scene = @import("raster").scene;
const Vec = scene.Vec;
const V = ct.Value;
const stride = 24;

const Part = struct {
    count: usize = 0,
    cursor: usize = 0,
    lo: [3]f32 = undefined,
    hi: [3]f32 = undefined,
    name: []const u8 = "",
    rgb: Vec = undefined,
    fn include(p: *Part, v: Vec) bool {
        for ([_]f64{ v.x, v.y, v.z }, 0..) |value, k| {
            if (!(@abs(value) <= std.math.floatMax(f32))) return false;
            const x: f32 = @floatCast(value);
            if (p.count == 0 or x < p.lo[k]) p.lo[k] = x;
            if (p.count == 0 or x > p.hi[k]) p.hi[k] = x;
        }
        p.count += 1;
        return true;
    }
};

fn linear(value: f64) f64 {
    const x = @min(1, @max(0, value));
    return if (x <= 0.04045) x / 12.92 else std.math.pow(f64, (x + 0.055) / 1.055, 2.4);
}

const Text = struct {
    alloc: std.mem.Allocator,
    bytes: std.ArrayList(u8) = .empty,
    fn put(s: *Text, str: []const u8) !void {
        try s.bytes.appendSlice(s.alloc, str);
    }
    fn print(s: *Text, comptime fmt: []const u8, args: anytype) !void {
        try s.bytes.print(s.alloc, fmt, args);
    }
    fn comma(s: *Text, i: usize) !void {
        if (i != 0) try s.put(",");
    }
    fn name(s: *Text, str: []const u8, i: usize) !void {
        if (str.len == 0) return s.print("\"Mesh {d}\"", .{i + 1});
        try s.put("\"");
        for (str) |ch| {
            if (ch < 32 or ch == '"' or ch == '\\') try s.print("\\u{x:0>4}", .{ch}) else try s.bytes.append(s.alloc, ch);
        }
        try s.put("\"");
    }
    fn directory(s: *Text, parts: []const *const Part, binary: usize) !void {
        try s.put("{\"asset\":{\"version\":\"2.0\",\"generator\":\"ct.space\"},\"scene\":0,\"scenes\":[{\"nodes\":[");
        for (0..parts.len) |i| {
            try s.comma(i);
            try s.print("{d}", .{i});
        }
        try s.put("]}],\"nodes\":[");
        for (parts, 0..) |p, i| {
            try s.comma(i);
            try s.print("{{\"mesh\":{d},\"name\":", .{i});
            try s.name(p.name, i);
            try s.put("}");
        }
        try s.put("],\"meshes\":[");
        for (parts, 0..) |p, i| {
            try s.comma(i);
            try s.put("{\"name\":");
            try s.name(p.name, i);
            try s.put(",\"primitives\":[{\"attributes\":{");
            try s.print("\"POSITION\":{d},\"NORMAL\":{d}}},\"material\":{d}", .{ i * 2, i * 2 + 1, i });
            try s.put(",\"mode\":4}]}");
        }
        try s.put("],\"materials\":[");
        for (parts, 0..) |p, i| {
            try s.comma(i);
            try s.put("{\"doubleSided\":true,\"pbrMetallicRoughness\":{\"metallicFactor\":0,\"roughnessFactor\":0.8,\"baseColorFactor\":[");
            try s.print("{d},{d},{d},1", .{ linear(p.rgb.x), linear(p.rgb.y), linear(p.rgb.z) });
            try s.put("]}}");
        }
        try s.put("],\"accessors\":[");
        for (parts, 0..) |p, i| {
            try s.comma(i);
            try s.print("{{\"bufferView\":{d},\"componentType\":5126,\"type\":\"VEC3\",\"count\":{d}", .{ i, p.count });
            inline for (.{ "min", "max" }, .{ p.lo, p.hi }) |key, xyz| {
                try s.print(",\"{s}\":[{d},{d},{d}]", .{ key, @as(f64, xyz[0]), @as(f64, xyz[1]), @as(f64, xyz[2]) });
            }
            try s.print("}},{{\"bufferView\":{d},\"componentType\":5126,\"type\":\"VEC3\",\"count\":{d},\"byteOffset\":12}}", .{ i, p.count });
        }
        try s.put("],\"bufferViews\":[");
        for (parts, 0..) |p, i| {
            try s.comma(i);
            try s.print("{{\"buffer\":0,\"byteOffset\":{d},\"byteLength\":{d},\"byteStride\":{d},\"target\":34962}}", .{ p.cursor, p.count * stride, stride });
        }
        try s.print("],\"buffers\":[{{\"byteLength\":{d}}}]}}", .{binary});
        while (s.bytes.items.len % 4 != 0) try s.put(" ");
    }
};

fn triangle(dst: []u8, t: scene.Tri) void {
    const n = t.b.sub(t.a).cross(t.c.sub(t.a));
    const len = @sqrt(n.dot(n));
    const norm = if (len == 0) scene.vec(0, 1, 0) else scene.vec(n.x / len, n.y / len, n.z / len);
    for ([_]Vec{ t.a, t.b, t.c }, 0..) |v, i| {
        const record = [_]f32{ @floatCast(v.x), @floatCast(v.y), @floatCast(v.z), @floatCast(norm.x), @floatCast(norm.y), @floatCast(norm.z) };
        @memcpy(dst[i * stride ..][0..stride], std.mem.asBytes(&record));
    }
}

pub fn write(c: ct.Call, v: V, s: *const scene.Scene) V {
    if (s.tri.items.len == 0) return c.fail("GLB 需要至少一个可见三角面");
    var group: [64]Part = @splat(.{});
    for (s.tri.items, 0..) |t, index| {
        if (index % 256 == 0 and c.cancelled()) return null;
        const p = &group[t.mesh];
        if (!p.include(t.a) or !p.include(t.b) or !p.include(t.c)) return c.fail("GLB 顶点超出浮点数范围");
    }
    var parts: [64]*const Part = undefined;
    var n: usize = 0;
    var binary: usize = 0;
    const models = c.get(v, "meshes");
    for (group[0..s.meshes], 0..) |*p, i| {
        if (p.count == 0) continue;
        p.name = c.slice(c.get(c.at(models, i), "name")) orelse "";
        p.rgb = s.colors[i];
        p.cursor = binary;
        binary += p.count * stride;
        parts[n] = p;
        n += 1;
    }
    var json: Text = .{ .alloc = c.allocator() };
    defer json.bytes.deinit(json.alloc);
    json.directory(parts[0..n], binary) catch return c.fail("无法生成 GLB 目录或文件过大");
    const text = json.bytes.items;
    const total = 28 + text.len + binary;
    if (total > std.math.maxInt(u32)) return c.fail("无法生成 GLB 目录或文件过大");
    var dst: @import("output") = .{ .call = c, .name = "scene.glb" };
    defer dst.deinit();
    const header = [_]u32{ 0x46546c67, 2, @intCast(total), @intCast(text.len), 0x4e4f534a };
    const bin = [_]u32{ @intCast(binary), 0x004e4942 };
    dst.bytes(std.mem.asBytes(&header));
    dst.bytes(text);
    dst.bytes(std.mem.asBytes(&bin));
    for (s.tri.items, 0..) |t, index| {
        if (index % 256 == 0 and !c.progress(scene.f(index) / scene.f(s.tri.items.len), "正在写入 GLB 网格")) return c.fail("已取消");
        // Scene.build emits the faces of each mesh contiguously, in model order.
        const p = &group[t.mesh];
        if (dst.failed) return c.fail(dst.reason);
        if (dst.pos() != 28 + text.len + p.cursor) return c.fail("GLB 网格顺序与目录不符");
        triangle(dst.take(3 * stride) orelse return c.fail(dst.reason), t);
        p.cursor += 3 * stride;
    }
    return dst.finish(v, "glb");
}
