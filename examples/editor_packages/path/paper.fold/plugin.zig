const std = @import("std");
const ct = @import("cutrans");
const Value = ct.Value;

// 坐标从左上角量起，纸面两个方向分别归一化。折线两边有独立的反解。
const Point = struct {
    x: f64,
    y: f64,

    fn read(c: ct.Call, value: Value) ?Point {
        if (c.kind(c.get(value, "x")) != ct.abi.CT_NUMBER or
            c.kind(c.get(value, "y")) != ct.abi.CT_NUMBER) return null;
        const p = Point{ .x = c.number(value, "x"), .y = c.number(value, "y") };
        return if (p.x >= 0 and p.x <= 1 and p.y >= 0 and p.y <= 1) p else null;
    }

    fn write(p: Point, c: ct.Call) Value {
        const out = c.object() orelse return null;
        if (!c.putNumber(out, "x", p.x) or !c.putNumber(out, "y", p.y)) return null;
        return out;
    }
};

const Side = struct {
    vertical: bool,
    sign: f64,
    branch: ct.String,
    label: ct.String,

    fn map(side: Side, p: Point, reverse: bool) ?Point {
        const a = if (side.vertical) p.x else p.y;
        const b = if (reverse) (1 + side.sign * a) / 2 else side.sign * (2 * a - 1);
        if (b < 0) return null;
        return if (side.vertical) .{ .x = b, .y = p.y } else .{ .x = p.x, .y = b };
    }
};

fn sides(c: ct.Call, row: Value) [2]Side {
    if (c.matches(row, "axis", "左右")) return .{
        .{ .vertical = true, .sign = -1, .branch = "left", .label = "左半" },
        .{ .vertical = true, .sign = 1, .branch = "right", .label = "右半" },
    };
    return .{
        .{ .vertical = false, .sign = -1, .branch = "top", .label = "上半" },
        .{ .vertical = false, .sign = 1, .branch = "bottom", .label = "下半" },
    };
}

export fn ct_locate(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    var path = raw.text.?(c.get(q, "path"));
    const row = c.pathRow(values, &path, "folds");
    if (row == null or !ct.equal(path, "/sheet")) return c.fail("请指定折痕所用的底纸");
    const hits = c.array() orelse return null;
    const p = Point.read(c, c.get(q, "position")) orelse return hits;
    for (sides(c, row)) |side| {
        if (c.get(q, "branch") != null and !c.matches(q, "branch", std.mem.span(side.branch))) continue;
        const dest = side.map(p, c.number(q, "reverse") != 0) orelse continue;
        const hit = c.locationHit(dest.write(c) orelse return null) orelse return null;
        if (!c.putText(hit, "branch", side.branch) or !c.putText(hit, "label", side.label)) return null;
        c.append(hits, hit);
    }
    return hits;
}

export fn ct_render(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const marks = c.array() orelse return null;
    const seed = Point.read(c, values) orelse return c.fail("印心须在纸内");
    c.append(marks, seed.write(c) orelse return null);
    const folds = c.get(values, "folds");
    const query = c.object() orelse return null;
    for (0..c.count(folds)) |i| {
        const row = c.at(folds, i);
        const child = c.read(@intFromFloat(c.number(row, "sheet")), query) orelse return null;
        const src = c.get(child, "marks");
        if (c.kind(src) != ct.abi.CT_ARRAY) return c.fail("底纸缺少印点");
        // 每份底纸展开后生成两套印点，过深的递归会指数增长。
        if (c.count(marks) + 2 * c.count(src) > 1024) return c.fail("叠印超过 1024 个印点，请减少折叠层数");
        const halves = sides(c, row);
        for (0..c.count(src)) |j| {
            const p = Point.read(c, c.at(src, j)) orelse return c.fail("底纸印点超出纸面");
            for (halves) |side| {
                const dest = side.map(p, true) orelse return null;
                c.append(marks, dest.write(c) orelse return null);
            }
        }
    }
    const out = c.object() orelse return null;
    c.put(out, "marks", marks);
    return out;
}
