//! Assemble one world-space triangle stream for posing, drawing, picking and GLB.
const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const Call = ct.Call;
pub const rad = std.math.pi / 180.0;
pub fn f(i: anytype) f64 {
    return @floatFromInt(i);
}
pub const Vec = struct {
    x: f64,
    y: f64,
    z: f64,
    pub fn xyz(c: Call, v: V) Vec {
        return vec(c.number(v, "x"), c.number(v, "y"), c.number(v, "z"));
    }
    pub fn add(a: Vec, b: Vec) Vec {
        return vec(a.x + b.x, a.y + b.y, a.z + b.z);
    }
    pub fn sub(a: Vec, b: Vec) Vec {
        return vec(a.x - b.x, a.y - b.y, a.z - b.z);
    }
    pub fn mul(a: Vec, b: f64) Vec {
        return vec(a.x * b, a.y * b, a.z * b);
    }
    pub fn dot(a: Vec, b: Vec) f64 {
        return a.x * b.x + a.y * b.y + a.z * b.z;
    }
    pub fn cross(a: Vec, b: Vec) Vec {
        return vec(a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x);
    }
    pub fn unit(a: Vec) Vec {
        const d = @sqrt(a.dot(a));
        return if (d != 0) a.mul(1 / d) else vec(0, 0, 0);
    }
};
pub fn vec(x: f64, y: f64, z: f64) Vec {
    return .{ .x = x, .y = y, .z = z };
}
pub fn direction(a: f64, b: f64) Vec {
    return vec(@sin(a) * @cos(b), @sin(b), @cos(a) * @cos(b));
}
pub fn color(c: Call, v: V, key: ct.String) ?Vec {
    const s = c.slice(c.get(v, key)) orelse return null;
    if (s.len != 7 or s[0] != '#') return null;
    var rgb: u32 = 0;
    for (s[1..]) |ch| {
        const n = switch (ch) {
            '0'...'9' => ch - '0',
            'a'...'f' => ch - 'a' + 10,
            'A'...'F' => ch - 'A' + 10,
            else => return null,
        };
        rgb = rgb * 16 + n;
    }
    return vec(f(rgb >> 16), f((rgb >> 8) & 255), f(rgb & 255)).mul(1.0 / 255.0);
}

const Keys = struct {
    a: V = null,
    b: V = null,
    weight: f64 = 0,
    fn sample(c: Call, v: V, t: f64) Keys {
        const keys = c.get(v, "keys");
        const count = c.count(keys);
        if (count == 0) return .{};
        // All channels share the same strictly increasing time axis.
        var lo: usize = 0;
        var hi = count;
        while (lo < hi) {
            const mid = (lo + hi) / 2;
            if (c.number(c.at(keys, mid), "t") <= t) lo = mid + 1 else hi = mid;
        }
        const a = c.at(keys, lo -| 1);
        if (lo == 0 or lo == count) return .{ .a = a, .b = a };
        const b = c.at(keys, lo);
        const interval = [_]ct.audio.CurveKey{ .{ .t = c.number(a, "t"), .value = 0 }, .{ .t = c.number(b, "t"), .value = 1 } };
        return .{ .a = a, .b = b, .weight = ct.audio.curveSample(&interval, t, 0) };
    }
    fn key(k: Keys, c: Call, name: ct.String, default: f64) f64 {
        return if (k.a == null) default else c.number(k.a, name) * (1 - k.weight) + c.number(k.b, name) * k.weight;
    }
    fn ordered(c: Call, v: V) bool {
        const keys = c.get(v, "keys");
        var last: f64 = -1;
        for (0..c.count(keys)) |i| {
            const t = c.number(c.at(keys, i), "t");
            if (t <= last) return false;
            last = t;
        }
        return true;
    }
};
fn vertex(c: Call, vertices: V, face: V, index: ct.String) Vec {
    return Vec.xyz(c, c.at(vertices, @intFromFloat(c.number(face, index))));
}
pub fn validate(c: Call, v: V) V {
    const models = c.get(v, "meshes");
    if (color(c, v, "background") == null) return c.str("底色应为 #RRGGBB");
    if (!Keys.ordered(c, c.get(v, "camera"))) return c.str("镜头关键帧时间须严格递增");
    for (0..c.count(models)) |i| {
        const m = c.at(models, i);
        const vs = c.get(m, "vertices");
        const fs = c.get(m, "faces");
        if (color(c, m, "color") == null) return c.str("模型颜色应为 #RRGGBB");
        if (!Keys.ordered(c, m)) return c.str("模型关键帧时间须严格递增");
        for (0..c.count(fs)) |j| {
            const face = c.at(fs, j);
            const n = f(c.count(vs));
            if (c.number(face, "a") >= n or c.number(face, "b") >= n or c.number(face, "c") >= n) {
                var buf: [160]u8 = undefined;
                const msg = std.fmt.bufPrintSentinel(&buf, "模型 {d} 的面 {d} 引用了不存在的顶点（顶点索引从 0 开始）", .{ i + 1, j + 1 }, 0) catch return c.str("不存在的顶点");
                return c.str(msg.ptr);
            }
            const a = vertex(c, vs, face, "a");
            const b = vertex(c, vs, face, "b");
            const d = vertex(c, vs, face, "c");
            const nrm = b.sub(a).cross(d.sub(a));
            if (nrm.dot(nrm) == 0) return c.str("自定义面的三个顶点重合或共线");
        }
    }
    return null;
}

const Transform = struct {
    x: Vec,
    y: Vec,
    z: Vec,
    o: Vec,
    fn at(c: Call, m: V, t: f64) Transform {
        const k = Keys.sample(c, m, t);
        const x = (c.number(m, "rx") + k.key(c, "rx", 0)) * rad;
        const y = (c.number(m, "ry") + k.key(c, "ry", 0)) * rad;
        const z = (c.number(m, "rz") + k.key(c, "rz", 0)) * rad;
        const s = k.key(c, "scale", 1);
        const ex = vec(@cos(z) * @cos(y), @sin(z) * @cos(y), -@sin(y));
        const ey = vec(-@sin(z), @cos(z), 0);
        const up = ey.mul(@cos(x)).add(ex.cross(ey).mul(@sin(x)));
        const offset = vec(k.key(c, "x", 0), k.key(c, "y", 0), k.key(c, "z", 0));
        return .{ .x = ex.mul(s * c.number(m, "sx")), .y = up.mul(s * c.number(m, "sy")), .z = ex.cross(up).mul(s * c.number(m, "sz")), .o = Vec.xyz(c, m).add(offset) };
    }
    fn world(m: Transform, p: Vec) Vec {
        return m.o.add(m.x.mul(p.x).add(m.y.mul(p.y).add(m.z.mul(p.z))));
    }
};
fn surface(ring: bool, u: f64, v: f64, tube: f64) Vec {
    if (!ring) return direction(u, v).mul(0.5);
    const r = 0.5 - tube + tube * @cos(v);
    return vec(r * @sin(u), tube * @sin(v), r * @cos(u));
}
pub const Tri = struct { a: Vec, b: Vec, c: Vec, mesh: usize };
pub const Scene = struct {
    alloc: std.mem.Allocator,
    tri: std.ArrayList(Tri) = .empty,
    meshes: usize,
    colors: [64]Vec = undefined,

    pub fn build(c: Call, v: V, t: f64) !Scene {
        const models = c.get(v, "meshes");
        var s: Scene = .{ .alloc = c.allocator(), .meshes = c.count(models) };
        if (s.meshes > 64) return error.TooManyMeshes;
        errdefer s.deinit();
        for (0..s.meshes) |i| {
            if (c.cancelled()) return error.Cancelled;
            try s.mesh(c, c.at(models, i), i, t);
        }
        return s;
    }
    pub fn deinit(s: *Scene) void {
        s.tri.deinit(s.alloc);
    }
    fn emit(s: *Scene, m: Transform, i: usize, a: Vec, b: Vec, d: Vec) void {
        s.tri.appendAssumeCapacity(.{ .a = m.world(a), .b = m.world(b), .c = m.world(d), .mesh = i });
    }
    fn mesh(s: *Scene, c: Call, m: V, i: usize, t: f64) !void {
        const tr = Transform.at(c, m, t);
        s.colors[i] = color(c, m, "color") orelse return error.InvalidColor;
        if (c.matches(m, "shape", "custom")) {
            const vs = c.get(m, "vertices");
            const fs = c.get(m, "faces");
            try s.tri.ensureUnusedCapacity(s.alloc, c.count(fs));
            for (0..c.count(fs)) |j| {
                if (j % 256 == 0 and c.cancelled()) return error.Cancelled;
                const face = c.at(fs, j);
                s.emit(tr, i, vertex(c, vs, face, "a"), vertex(c, vs, face, "b"), vertex(c, vs, face, "c"));
            }
        } else if (c.matches(m, "shape", "box")) {
            try s.tri.ensureUnusedCapacity(s.alloc, 12);
            const axis = [_]Vec{ vec(0.5, 0, 0), vec(0, 0.5, 0), vec(0, 0, 0.5) };
            for (0..6) |j| {
                const n = axis[j % 3].mul(if (j < 3) 1 else -1);
                const u = axis[(j + 1) % 3];
                const v = n.cross(u).mul(2);
                const a = n.sub(u).sub(v);
                const d = n.add(u).add(v);
                s.emit(tr, i, a, n.add(u).sub(v), d);
                s.emit(tr, i, a, d, n.sub(u).add(v));
            }
        } else if (c.matches(m, "shape", "cylinder") or c.matches(m, "shape", "cone")) {
            const cone = c.matches(m, "shape", "cone");
            try s.tri.ensureUnusedCapacity(s.alloc, if (cone) 64 else 128);
            const top = vec(0, 0.5, 0);
            const base = vec(0, -0.5, 0);
            for (0..32) |j| {
                const a = direction(f(j * 360) * rad / 32, 0).mul(0.5);
                const b = direction(f((j + 1) * 360) * rad / 32, 0).mul(0.5);
                const p = base.add(a);
                const q = base.add(b);
                s.emit(tr, i, base, q, p);
                if (cone) s.emit(tr, i, p, q, top) else {
                    const r = top.add(b);
                    const u = top.add(a);
                    s.emit(tr, i, p, q, r);
                    s.emit(tr, i, p, r, u);
                    s.emit(tr, i, top, u, r);
                }
            }
        } else {
            const ring = c.matches(m, "shape", "torus");
            const cols: usize = if (ring) 64 else 32;
            const rows: usize = if (ring) 12 else 16;
            try s.tri.ensureUnusedCapacity(s.alloc, rows * cols * 2);
            const step = 360 * rad / f(cols);
            const dv = (if (ring) @as(f64, 360) else 180) * rad / f(rows);
            const tube = c.number(m, "tube");
            for (0..cols) |j| {
                for (0..rows) |l| {
                    const u = f(j) * step;
                    const v = f(l) * dv - (if (ring) @as(f64, 0) else 90 * rad);
                    const a = surface(ring, u, v, tube);
                    const d = surface(ring, u + step, v + dv, tube);
                    if (ring or l > 0) s.emit(tr, i, a, surface(ring, u + step, v, tube), d);
                    if (ring or l + 1 < rows) s.emit(tr, i, a, d, surface(ring, u, v + dv, tube));
                }
            }
        }
    }
};

pub const Camera = struct {
    right: Vec,
    up: Vec,
    front: Vec,
    eye: Vec,
    focal: f64,
    w: f64,
    h: f64,
    pub fn init(c: Call, v: V, editor: V, t: f64, w: f64, h: f64) Camera {
        const free = editor != null and c.number(editor, "free") != 0;
        const m = if (free) editor else c.get(v, "camera");
        const k = if (free) Keys{} else Keys.sample(c, m, t);
        const yaw = (c.number(m, "yaw") + k.key(c, "yaw", 0)) * rad;
        const pitch = (c.number(m, "pitch") + k.key(c, "pitch", 0)) * rad;
        const back = direction(yaw, pitch);
        const right = vec(@cos(yaw), 0, -@sin(yaw));
        return .{ .right = right, .up = back.cross(right), .front = back.mul(-1), .eye = Vec.xyz(c, m).add(back.mul(c.number(m, "distance") * k.key(c, "zoom", 1))), .focal = 0.5 * h / @tan(rad * 0.5 * c.number(m, "fov")), .w = w, .h = h };
    }
    pub fn view(cam: Camera, p: Vec) Vec {
        const q = p.sub(cam.eye);
        return vec(q.dot(cam.right), q.dot(cam.up), q.dot(cam.front));
    }
    pub fn project(cam: Camera, p: Vec) Vec {
        return vec(0.5 * cam.w + cam.focal * p.x / p.z, 0.5 * cam.h - cam.focal * p.y / p.z, 1 / p.z);
    }
};
