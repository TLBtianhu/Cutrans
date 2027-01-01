//! Group upstream reads by the actual source rectangle. A style-only read
//! never asks for a pixel, even if another part samples the same source.
const std = @import("std");
const ct = @import("cutrans");
pub const rig = @import("rig.zig");
const C = ct.Call;
const V = ct.Value;
const L = ct.Layers;
const Region = ct.Region;
const max = rig.max;
const text = rig.text;
const f = rig.f;
const u = rig.u;
const Need = ?Region;
const Read = struct { need: Need, layers: V };

fn single(x: f64) f32 {
    return @floatCast(x);
}
fn integer(x: anytype) i32 {
    return @intFromFloat(x);
}

// Bound both bilinear neighbours of the four extreme output sample centres.
// Round to f32 at exactly the same point as the sampling loop below.
fn sourceRect(m: rig.Mat, out: Region, w: f64, h: f64) Need {
    if (m.resting()) return out;
    const r = m.back() orelse return null;
    var x0 = w;
    var y0 = h;
    var x1: f64 = 0;
    var y1: f64 = 0;
    for (0..4) |k| {
        const x = f(out.x) + (if (k & 1 != 0) f(out.width) - 0.5 else 0.5);
        const y = f(out.y) + (if (k >> 1 != 0) f(out.height) - 0.5 else 0.5);
        const q = r.map(x, y);
        const a: f64 = @floor(single(q.x - 0.5));
        const b: f64 = @floor(single(q.y - 0.5));
        x0 = @min(x0, a);
        x1 = @max(x1, a + 2);
        y0 = @min(y0, b);
        y1 = @max(y1, b + 2);
    }
    if (x0 >= w or y0 >= h or x1 <= 0 or y1 <= 0) return null;
    const x = integer(@max(0, x0));
    const y = integer(@max(0, y0));
    return .{ .x = x, .y = y, .width = integer(@min(w, x1)) - x, .height = integer(@min(h, y1)) - y };
}

fn bounds(src: []const u8, r: Region) ?[4]i32 {
    var box = [4]i32{ r.width, r.height, -1, -1 };
    for (0..u(r.height)) |y| {
        const row = src[4 * y * u(r.width) ..];
        var a: usize = 0;
        var b = u(r.width) - 1;
        while (a < r.width and row[4 * a + 3] == 0) a += 1;
        if (a == r.width) continue;
        while (row[4 * b + 3] == 0) b -= 1;
        box[0] = @min(box[0], @as(i32, @intCast(a)));
        box[1] = @min(box[1], @as(i32, @intCast(y)));
        box[2] = @max(box[2], @as(i32, @intCast(b)));
        box[3] = @intCast(y);
    }
    return if (box[3] < 0) null else box;
}

fn move(planes: L.Planes, dst: ?[]u8, cover: ?[]u8, src: Region, out: Region, m: rig.Mat) void {
    const box = if (planes.mask != null) [4]i32{ 0, 0, src.width - 1, src.height - 1 } else bounds(planes.pixels orelse return, src) orelse return;
    var x0: f64 = std.math.inf(f64);
    var y0 = x0;
    var x1 = -x0;
    var y1 = x1;
    for (0..4) |k| {
        const x = f(src.x) + (if (k & 1 != 0) f(box[2]) + 2 else f(box[0]) - 1);
        const y = f(src.y) + (if (k >> 1 != 0) f(box[3]) + 2 else f(box[1]) - 1);
        const p = m.map(x, y);
        x0 = @min(x0, p.x);
        x1 = @max(x1, p.x);
        y0 = @min(y0, p.y);
        y1 = @max(y1, p.y);
    }
    const r = m.back() orelse return;
    if (x0 >= f(out.x + out.width) or y0 >= f(out.y + out.height) or x1 < f(out.x) or y1 < f(out.y)) return;
    const left = integer(@max(f(out.x), @floor(x0)));
    const right = integer(@min(f(out.x + out.width - 1), @ceil(x1)));
    const top = integer(@max(f(out.y), @floor(y0)));
    const bottom = integer(@min(f(out.y + out.height - 1), @ceil(y1)));
    for (u(top)..u(bottom) + 1) |y| for (u(left)..u(right) + 1) |x| {
        const p = r.map(f(x) + 0.5, f(y) + 0.5);
        const a = single(p.x - 0.5);
        const b = single(p.y - 0.5);
        if (!(a > f(src.x - 1) and b > f(src.y - 1) and a < f(src.x + src.width) and b < f(src.y + src.height))) continue;
        const i = integer(@floor(a));
        const j = integer(@floor(b));
        const fx = a - @floor(a);
        const fy = b - @floor(b);
        var sum: [4]f32 = @splat(0);
        var flat: f32 = 0;
        for (0..4) |k| {
            const qx = i + @as(i32, @intCast(k & 1)) - src.x;
            const qy = j + @as(i32, @intCast(k >> 1)) - src.y;
            if (qx < 0 or qy < 0 or qx >= src.width or qy >= src.height) continue;
            const idx = u(qy) * u(src.width) + u(qx);
            const part = (if (k & 1 != 0) fx else 1 - fx) * (if (k >> 1 != 0) fy else 1 - fy);
            if (planes.pixels) |pixels| {
                const alpha = part * single(f(pixels[4 * idx + 3]));
                for (0..3) |ch| sum[ch] += alpha * single(f(pixels[4 * idx + ch]));
                sum[3] += alpha;
            }
            if (planes.mask) |mask| flat += part * single(f(mask[idx]));
        }
        const at = (y - u(out.y)) * u(out.width) + x - u(out.x);
        if (cover) |mask| mask[at] = @intFromFloat(flat + 0.5);
        if (sum[3] < 0.5) continue;
        for (0..3) |ch| dst.?[4 * at + ch] = @intFromFloat(sum[ch] / sum[3] + 0.5);
        dst.?[4 * at + 3] = @intFromFloat(sum[3] + 0.5);
    };
}

fn read(c: C, source: u64, parts: V, pending: *const [max]bool, needs: *const [max]Need, start: usize, w: f64, h: f64) V {
    const keys = c.array() orelse return null;
    const need = needs[start];
    for (start..c.count(parts)) |i| {
        if (!pending[i] or !std.meta.eql(needs[i], need)) continue;
        const key = c.get(c.at(parts, i), "layer");
        const s = c.slice(key) orelse continue;
        if (s.len == 0) continue;
        for (0..c.count(keys)) |j| {
            if (ct.equal(c.text(c.at(keys, j)) orelse continue, s)) break;
        } else c.append(keys, key);
    }
    if (c.count(keys) == 0) return null;
    const q = (if (need != null) L.request(c, keys, need) else L.styleRequest(c, keys)) orelse return null;
    const canvas = c.read(source, q) orelse return null;
    const actual = Region.parse(c, canvas) orelse return c.fail("分层图像的尺寸或区域与请求不符");
    const layers = c.get(canvas, "layers");
    if (c.number(canvas, "width") != w or c.number(canvas, "height") != h or L.styleOnly(c, canvas) != (need == null) or
        (need != null and !std.meta.eql(actual, need.?)) or c.kind(layers) != ct.abi.CT_ARRAY) return c.fail("分层图像的尺寸或区域与请求不符");
    for (0..c.count(keys)) |i| if (c.byKey(layers, c.text(c.at(keys, i)) orelse return null) == null) return c.fail("上游未返回部件绑定的图层");
    return layers;
}

fn rowFor(c: C, part: V, layer: V, p: rig.Pose) V {
    const style: L.Style = if (layer != null) L.style(c, layer) orelse return c.fail("图层或混合模式无效") else .{};
    const row = c.object() orelse return null;
    c.put(row, "$id", c.get(part, "$id"));
    c.put(row, "name", c.get(part, "name"));
    if (!c.putBool(row, "visible", layer != null and style.visible != 0 and p.shown and c.number(part, "hidden") == 0) or
        !c.putNumber(row, "opacity", style.opacity * p.opacity) or !c.putBool(row, "clip", style.clip != 0)) return null;
    if (layer != null) c.put(row, "blend", c.get(layer, "blend"));
    return row;
}

fn subset(c: C, all: V, keys: V, style: bool) V {
    const q = c.object() orelse return null;
    const parts = c.array() orelse return null;
    c.put(q, "keys", keys);
    const ids = c.selectKeys("/parts", q) orelse return null;
    for (0..c.count(ids)) |i| {
        const part = c.byKey(all, c.text(c.at(ids, i)) orelse return null) orelse return c.fail("请求了不存在的部件键");
        c.append(parts, part);
    }
    var i: usize = 0;
    while (!style and i < c.count(parts)) : (i += 1) {
        const key = text(c, c.at(parts, i), "parent");
        if (key[0] == 0 or c.byKey(parts, key) != null) continue;
        const parent = c.byKey(all, key) orelse return c.fail("缺少上级部件");
        if (c.count(parts) >= max) return c.fail("部件过多");
        c.append(parts, parent);
    }
    return parts;
}

fn clipped(c: C, row: V) bool {
    return row != null and c.number(row, "clip") != 0 and c.number(row, "visible") != 0 and c.number(row, "opacity") != 0;
}

pub fn render(c: C, v: V, trial: rig.Trial, request: V, solved: ?*rig.Poses) V {
    const source: u64 = @intFromFloat(c.number(v, "source"));
    if (source == 0) return c.fail("请选择分层图像");
    const all = c.get(v, "parts");
    const keys = c.get(request, "layerKeys");
    const styleOnly = L.styleOnly(c, request);
    var parts = (if (solved == null and c.count(keys) != 0) subset(c, all, keys, styleOnly) else all) orelse return null;
    const w = c.number(request, "width");
    const h = c.number(request, "height");
    var n = c.count(parts);
    const out = Region.parse(c, request) orelse return c.fail("取样区域无效");
    if (n > max or (keys != null and c.kind(keys) != ct.abi.CT_ARRAY)) return c.fail("部件或图层键数组无效");
    var pending: [max]bool = @splat(false);
    var requested: [max]bool = @splat(false);
    if (c.count(keys) == 0) @memset(pending[0..n], true);
    for (0..c.count(keys)) |i| {
        const at = c.index(parts, c.at(keys, i)) orelse return c.fail("请求了不存在的部件键");
        pending[at] = true;
        requested[at] = true;
    }
    var work: rig.Poses = undefined;
    const poses = solved orelse &work;
    var needs: [max]Need = @splat(null);
    var planes: [max]V = @splat(null);
    var rows: [max]V = @splat(null);
    var reads: [max]Read = undefined;
    var used: usize = 0;
    while (true) {
        if (solved == null and !rig.solve(c, v, parts, w, h, c.number(request, "t"), trial, poses, &pending, if (styleOnly) .style else .draw)) return null;
        for (0..n) |i| {
            if (!pending[i]) continue;
            const visible = poses[i].shown and poses[i].opacity > 0 and c.number(c.at(parts, i), "hidden") == 0;
            needs[i] = if (!styleOnly and (visible or requested[i])) sourceRect(poses[i].m, out, w, h) else null;
        }
        for (0..n) |i| {
            if (!pending[i]) continue;
            const part = c.at(parts, i);
            const key = text(c, part, "layer");
            if (key[0] != 0) {
                for (reads[0..used]) |entry| {
                    if (!std.meta.eql(entry.need, needs[i])) continue;
                    planes[i] = c.byKey(entry.layers, key);
                    if (planes[i] != null) break;
                }
                if (planes[i] == null) {
                    const layers = read(c, source, parts, &pending, &needs, i, w, h) orelse return null;
                    reads[used] = .{ .need = needs[i], .layers = layers };
                    used += 1;
                    planes[i] = c.byKey(layers, key);
                }
            }
            rows[i] = rowFor(c, part, planes[i], poses[i]) orelse return null;
            pending[i] = false;
        }
        // Only expand to the full order if a visible clip needs its neighbour.
        // Move solved rows backwards, keeping all previous sample requests.
        if (parts != all) {
            for (rows[0..n]) |row| {
                if (clipped(c, row)) break;
            } else break;
            parts = all orelse return null;
            const total = c.count(parts);
            if (total > max) return c.fail("部件过多");
            for (0..n) |j| {
                const i = n - 1 - j;
                if (rows[i] == null) continue;
                const at = c.index(all, c.get(rows[i], "$id")) orelse return c.fail("部件顺序无效");
                if (at < i) return c.fail("部件顺序无效");
                if (at == i) continue;
                rows[at] = rows[i];
                rows[i] = null;
                planes[at] = planes[i];
                planes[i] = null;
                poses[at] = poses[i];
                needs[at] = needs[i];
            }
            @memset(&requested, false);
            n = total;
        }
        var more = false;
        for (1..@max(1, n)) |i| {
            if (rows[i - 1] != null or !clipped(c, rows[i])) continue;
            pending[i - 1] = true;
            more = true;
        }
        if (!more) break;
    }
    const list = c.array() orelse return null;
    for (rows[0..n]) |row| if (row != null) {
        c.append(list, row);
    };
    const result = L.begin(c, list, request) orelse return null;
    const chosen = c.get(result, "layers");
    for (0..c.count(chosen)) |i| {
        const item = c.at(chosen, i);
        const style = L.style(c, item) orelse return c.fail("部件混合模式无效");
        if (!L.wantsPixels(c, request, style)) continue;
        const at = c.index(parts, c.get(item, "$id")) orelse continue;
        const layer = planes[at] orelse continue;
        const src = needs[at] orelse continue;
        const data = L.data(c, layer, L.pixelCount(src)) orelse return c.fail("分层图像的像素或遮罩长度无效");
        if (poses[at].m.resting()) {
            inline for (.{ "pixels", "mask" }) |field| if (c.get(layer, field)) |bytes| {
                c.put(item, field, bytes);
            };
        } else if (data.pixels != null or data.mask != null) {
            const image = if (data.pixels != null) c.buffer(out.byteCount()) orelse return null else null;
            const mask = if (data.mask != null) c.buffer(L.pixelCount(out)) orelse return null else null;
            move(data, if (image) |b| b.bytes else null, if (mask) |b| b.bytes else null, src, out, poses[at].m);
            if (image) |b| c.put(item, "pixels", b.value);
            if (mask) |b| c.put(item, "mask", b.value);
        }
    }
    return result;
}
