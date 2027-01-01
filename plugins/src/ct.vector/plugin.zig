const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const C = ct.Call;
const parts_api = @import("parts");
const vec = parts_api.vec;
const text = parts_api.text;

fn invalid(c: C, p: V, i: usize, why: ct.String) V {
    var buf: [256]u8 = undefined;
    const msg = std.fmt.bufPrintSentinel(&buf, "ct.vector 部件 {d}（/parts/@{s}）{s}", .{ i + 1, text(c, p, "$id"), why }, 0) catch return c.str(why);
    return c.str(msg);
}

export fn ct_validate(raw: *ct.CT, v: V) V {
    const c: C = .{ .raw = raw };
    const parts = c.get(v, "parts");
    for (0..c.count(parts)) |i| {
        const p = c.at(parts, i);
        if (text(c, p, "parent")[0] != 0 and (c.index(parts, c.get(p, "parent")) orelse i) >= i)
            return invalid(c, p, i, "上级必须在本部件前面");
        inline for (.{ "fill", "stroke" }) |field| if (vec.color(std.mem.span(text(c, p, field))) == null) return invalid(c, p, i, "填色和描边需用 #RRGGBB 或 #RRGGBBAA");
        if (c.matches(p, "kind", "path")) vec.parse(null, text(c, p, "d")) catch return invalid(c, p, i, "路径须以 M 开始，使用绝对命令 M L Q C Z");
        const keys = c.get(p, "keys");
        for (1..@max(1, c.count(keys))) |j| if (c.number(c.at(keys, j - 1), "t") >= c.number(c.at(keys, j), "t")) return invalid(c, p, i, "关键帧时间必须递增");
    }
    return null;
}

export fn ct_render(raw: *ct.CT, v: V) V {
    return parts_api.paint(.{ .raw = raw }, v, 1, null);
}

export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c: C = .{ .raw = raw };
    if (!ct.equal(name, "key")) return c.fail("ct.vector 未知动作");
    const p = c.byKey(c.get(v, "parts"), text(c, args, "part")) orelse return c.fail("ct.vector 找不到部件");
    const keys = c.get(p, "keys");
    const t = parts_api.clock(c, v, c.request());
    if (t < 0 or t > 86400) return c.fail("ct.vector 关键帧时间超限");
    const n = c.count(keys);
    var at: usize = 0;
    while (at < n and c.number(c.at(keys, at), "t") < t) at += 1;
    if (at < n and c.number(c.at(keys, at), "t") == t) return v;
    const k = parts_api.sample(c, keys, t);
    const next = c.clone(p) orelse return null;
    const list = c.array() orelse return null;
    const key = c.object() orelse return null;
    if (!c.putNumber(key, "t", t) or !c.putText(key, "ease", k.ease)) return null;
    inline for (parts_api.channels) |field| if (!c.putNumber(key, field, @field(k, field))) return null;
    for (0..at) |i| c.append(list, c.at(keys, i));
    c.append(list, key);
    for (at..n) |i| c.append(list, c.at(keys, i));
    c.put(next, "keys", list);
    return parts_api.replace(c, v, next);
}
