//! A 10 ms RMS cell spans every source channel. The source has already
//! compensated its latency. Never shift the request by that latency again.
const std = @import("std");
const ct = @import("cutrans");
const hearing = @import("hearing");
const V = ct.Value;
const rate = hearing.rate;
const step = rate / 100;
const Span = struct {
    start: usize,
    end: usize,
    fn len(s: Span) usize {
        return s.end - s.start;
    }
};
pub fn suggest(c: ct.Call, v: V, args: V) !V {
    const begin = c.number(args, "start");
    const end = c.number(args, "end");
    const audio: u64 = @intFromFloat(c.number(v, "audio"));
    const cues = c.get(v, "cues");
    const count = c.count(cues);
    if (audio == 0 or count == 0) return c.fail("请先连接音频并填写时间轴");
    if (end < begin + 0.04 or end > begin + 120) return c.fail("分析范围需在 0.04 至 120 秒之间");
    const first = @round(begin * rate);
    const env = try c.allocator().alloc(f32, @intFromFloat((@round(end * rate) - first) / step));
    defer c.allocator().free(env);
    if (!hearing.levels(c, audio, begin, env)) return c.fail("读取校对音频失败，请检查 ct.audio 声道和采样数");
    const limit = @exp(@log(@as(f64, 10)) / 20 * c.number(args, "threshold"));
    var spans: std.ArrayList(Span) = .empty;
    defer spans.deinit(c.allocator());
    var i: usize = 0;
    while (i < env.len) {
        if (env[i] < limit) {
            i += 1;
            continue;
        }
        const start = i;
        while (i < env.len and env[i] >= limit) i += 1;
        if (i - start < 4) continue;
        if (spans.items.len > 0 and start - spans.items[spans.items.len - 1].end < 14) {
            spans.items[spans.items.len - 1].end = i;
        } else try spans.append(c.allocator(), .{ .start = start, .end = i });
    }
    if (spans.items.len == 0) return c.fail("没有检测到连续 40 毫秒的声音，请检查时段和门限");
    // Preserve the longest pauses. If more lines are needed, subdivide
    // the longest burst, leaving at least 40 ms on both sides.
    while (spans.items.len > count) {
        var gap: usize = std.math.maxInt(usize);
        var pick: usize = 0;
        for (1..spans.items.len) |k| {
            const n = spans.items[k].start - spans.items[k - 1].end;
            if (n < gap) {
                gap = n;
                pick = k;
            }
        }
        spans.items[pick - 1].end = spans.items[pick].end;
        _ = spans.orderedRemove(pick);
    }
    while (spans.items.len < count) {
        var pick: usize = 0;
        for (spans.items, 0..) |s, k| if (s.len() > spans.items[pick].len()) {
            pick = k;
        };
        const s = spans.items[pick];
        if (s.len() < 8) return c.fail("活动段过短，无法为每句保留 40 毫秒");
        const mid = s.start + s.len() / 2;
        spans.items[pick].end = mid;
        try spans.insert(c.allocator(), pick + 1, .{ .start = mid, .end = s.end });
    }
    const proposal = c.array() orelse return null;
    for (spans.items, 0..) |s, k| {
        const line = c.at(cues, k);
        const row = c.object() orelse return null;
        c.put(row, "cue", c.get(line, "$id"));
        c.put(row, "text", c.get(line, "text"));
        c.put(row, "oldStart", c.get(line, "start"));
        c.put(row, "oldEnd", c.get(line, "end"));
        _ = c.putNumber(row, "start", (first + @as(f64, @floatFromInt(s.start * step))) / rate);
        _ = c.putNumber(row, "end", (first + @as(f64, @floatFromInt(s.end * step))) / rate);
        c.append(proposal, row);
    }
    const next = c.clone(v) orelse return null;
    c.put(next, "suggestions", proposal);
    return next;
}
