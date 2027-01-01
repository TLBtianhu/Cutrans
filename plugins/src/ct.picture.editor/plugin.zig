const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const input = @import("source");
const text = input.text;
const read = input.read;
const bytes = input.bytes;

/// The finished picture, with the source on the left of a line to drag.
export fn ct_draw(raw_call: *ct.CT, values: V, view: V) V {
    const c: ct.Call = .{ .raw = raw_call };
    const after = c.preview();
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const done = bytes(c, c.get(after, "image"), w * h * 4) orelse return after;
    const result = c.buffer(w * h * 4) orelse return c.fail("内存不足");
    const out = result.bytes;
    @memcpy(out, done);
    const id: u64 = @intFromFloat(c.number(values, "source"));
    const pick = std.mem.eql(u8, text(c, view, "tool"), "pick");
    const at: usize = if (pick) w else @intFromFloat(@round(c.number(view, "split") * @as(f32, @floatFromInt(w))));
    if (id != 0 and at > 0) {
        const source = bytes(c, read(c, id, "image"), w * h * 4) orelse return c.fail("读不到来源画面");
        for (0..h) |y| @memcpy(out[4 * y * w ..][0 .. 4 * at], source[4 * y * w ..][0 .. 4 * at]);
    }
    if (!pick) {
        const scale: usize = @intFromFloat(@max(1, @round(c.scale())));
        for (0..h) |y| for (at -| scale..@min(w, at + scale)) |x| {
            out[4 * (y * w + x) ..][0..4].* = .{ 255, 210, 122, 255 };
        };
        const grip = 7 * scale;
        for (h / 2 -| 2 * grip..@min(h, h / 2 + 2 * grip)) |y| for (at -| grip / 2..@min(w, at + grip / 2)) |x| {
            out[4 * (y * w + x) ..][0..4].* = .{ 255, 210, 122, 255 };
        };
    }
    return result.value;
}
export fn ct_interact(raw_call: *ct.CT, values: V, view: V, event: V, gesture: V) V {
    const c: ct.Call = .{ .raw = raw_call };
    _ = gesture;
    const reply = c.object();
    const w = c.number(c.request(), "width");
    const x = c.number(event, "x");
    if (!std.mem.eql(u8, text(c, view, "tool"), "pick")) {
        const next = c.clone(view);
        c.put(next, "split", c.num(std.math.clamp(@round(x / w * 1000) / 1000, 0, 1)));
        c.put(reply, "view", next);
        return reply;
    }
    // Take the colour under the pointer for the chosen keying effect.
    const id: u64 = @intFromFloat(c.number(values, "source"));
    const wide: usize = @intFromFloat(w);
    const high: usize = @intFromFloat(c.number(c.request(), "height"));
    const chain = c.get(values, "chain");
    var row = c.byKey(chain, c.text(c.get(view, "effect")) orelse "");
    if (row == null or !std.mem.eql(u8, text(c, row, "effect"), "key")) {
        row = null;
        for (0..c.count(chain)) |i| {
            const candidate = c.at(chain, i);
            if (std.mem.eql(u8, text(c, candidate, "effect"), "key")) {
                row = candidate;
                break;
            }
        }
    }
    if (row == null) return c.fail("先添加一个「抠像」效果，再吸取颜色");
    const source = bytes(c, if (id == 0) null else read(c, id, "image"), wide * high * 4) orelse return c.fail("读不到来源画面");
    const px: usize = @intFromFloat(std.math.clamp(x, 0, w - 1));
    const py: usize = @intFromFloat(std.math.clamp(c.number(event, "y"), 0, @as(f32, @floatFromInt(high)) - 1));
    var sum = [3]usize{ 0, 0, 0 };
    var n: usize = 0;
    for (py -| 2..@min(high, py + 3)) |yy| for (px -| 2..@min(wide, px + 3)) |xx| {
        for (&sum, 0..) |*s, k| s.* += source[4 * (yy * wide + xx) + k];
        n += 1;
    };
    var name: [8]u8 = undefined;
    const color = std.fmt.bufPrintSentinel(&name, "#{x:0>2}{x:0>2}{x:0>2}", .{ sum[0] / n, sum[1] / n, sum[2] / n }, 0) catch unreachable;
    const next = c.clone(values);
    const rows = c.clone(chain);
    const changed = c.clone(row);
    const key = c.clone(c.get(row, "key"));
    c.put(key, "color", c.str(color.ptr));
    c.put(changed, "key", key);
    c.setByKey(rows, c.text(c.get(row, "$id")) orelse return null, changed);
    c.put(next, "chain", rows);
    c.put(reply, "values", next);
    return reply;
}
