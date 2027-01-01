const ct = @import("cutrans");
const compose = @import("compose.zig");
const edit = @import("clips");
const V = ct.Value;

export fn ct_render(raw: *ct.CT, v: V) V {
    return compose.render(.{ .raw = raw }, v, "");
}

/// The same AV request and result as ct_render, excluding one stable track key.
/// Only the caller supplies the key. The project and its projection never store it.
export fn ct_edit_monitor(raw: *ct.CT, v: V, hidden: ct.String) V {
    return compose.render(.{ .raw = raw }, v, @import("std").mem.span(hidden));
}
export fn ct_locate(raw: *ct.CT, v: V) V {
    return compose.locate(.{ .raw = raw }, v);
}
export fn ct_validate(raw: *ct.CT, v: V) V {
    const c: ct.Call = .{ .raw = raw };
    const tracks = c.get(v, "tracks");
    for (0..c.count(tracks)) |i| {
        const clips = c.get(c.at(tracks, i), "clips");
        for (0..c.count(clips)) |j| {
            const keys = c.get(c.at(clips, j), "keys");
            var k: usize = 1;
            while (k < c.count(keys)) : (k += 1) {
                if (c.number(c.at(keys, k), "t") <= c.number(c.at(keys, k - 1), "t")) return c.str("片段的运动关键帧时间须递增");
            }
        }
    }
    return null;
}
export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c: ct.Call = .{ .raw = raw };
    if (ct.equal(name, "export")) return @import("movie.zig").write(c, v, args);
    if (ct.equal(name, "alignBeat")) return edit.alignBeat(c, v, args);
    if (ct.equal(name, "split")) return edit.apply(c, v, c.get(args, "track"), c.get(args, "clip"), c.number(args, "at"), .split);
    if (ct.equal(name, "key")) return edit.apply(c, v, c.get(args, "track"), c.get(args, "clip"), c.number(c.request(), "t"), .key);
    if (ct.equal(name, "toggle")) return edit.apply(c, v, c.get(args, "track"), null, 0, .toggle);
    return c.fail("未知剪辑动作");
}
