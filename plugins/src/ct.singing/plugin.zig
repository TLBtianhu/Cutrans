//! The composition owns the score and the chosen voice. Only the roll
//! editor uses selection, page, or pointer state.
const std = @import("std");
const ct = @import("cutrans");
const voice = @import("voice");
const hearing = @import("hearing");
const V = ct.Value;
const Call = ct.Call;
fn f(n: anytype) f64 {
    return @floatFromInt(n);
}
fn fine(x: f64, step: f64) f64 {
    return @round(x / step) * step;
}
const missing = "缺少歌声引擎 ct.singing.voice";

export fn ct_validate(raw: *ct.CT, v: V) V {
    const c = Call{ .raw = raw };
    const tempos = c.get(v, "tempos");
    var last: f64 = 0;
    for (0..c.count(tempos)) |i| {
        const beat = c.number(c.at(tempos, i), "beat");
        if (beat <= last) return c.str("速度变化的起点须大于零并严格递增，零拍请改初始速度");
        last = beat;
    }
    return null;
}
export fn ct_render(raw: *ct.CT, v: V) V {
    const c = Call{ .raw = raw };
    const w = ct.audio.window(c, c.request()) orelse return c.fail("音频采样范围无效");
    const pcm = c.buffer(ct.audio.size(w.frames, 1)) orelse return c.fail("分配歌声采样缓冲失败");
    const sing = voice.entry(c, "render") orelse return c.fail(missing);
    if (sing.invoke(voice.Render, .{ v, w.first, w.frames, f(w.rate), @as([*]f32, @ptrCast(@alignCast(pcm.bytes.ptr))) }) == 0) return c.fail("歌声合成失败");
    return ct.audio.value(c, pcm.value, 1, 0);
}
fn importBank(c: Call, v: V, args: V) V {
    const build = voice.entry(c, "import") orelse return c.fail(missing);
    const zip = c.data(c.asset(@intFromFloat(c.number(args, "file")))) orelse return c.fail("读不到选中的压缩包");
    var counts: [5]usize = @splat(0);
    const bank = build.invoke(voice.Import, .{ zip.ptr, zip.len, &counts }) orelse return null;
    const id = c.store("声库.ctdata", bank);
    if (id == 0) return null;
    const next = c.clone(v) orelse return null;
    _ = c.putNumber(next, "bank", f(id));
    _ = c.putText(next, "singer", "");
    var buf: [256]u8 = undefined;
    const note = std.fmt.bufPrintSentinel(&buf, "{d} 条录音，{d} 个发音。{d} 条没有音高标记，已自动估计。{d} 个发音缺少录音或标记无效", .{ counts[0], counts[1], counts[2], counts[3] + counts[4] }, 0) catch return null;
    if (!c.progress(1, note)) return c.fail("已取消导入声库");
    return next;
}
fn fromScore(c: Call, v: V, args: V) V {
    const sheet = c.read(@intFromFloat(c.number(args, "source")), null) orelse return c.fail("读不到乐谱");
    const bpm = c.number(sheet, "bpm");
    if (bpm < 20 or bpm > 400) return c.fail("乐谱初始速度超出歌声支持的 20 至 400 BPM");
    var buf: [192]u8 = undefined;
    const channel = c.number(args, "channel");
    const list = c.get(sheet, "notes");
    const rows = c.array() orelse return null;
    for (0..c.count(list)) |i| {
        const n = c.at(list, i);
        if (channel != 0 and c.number(n, "channel") != channel) continue;
        const duration = c.number(n, "duration");
        const pitch = c.number(n, "pitch");
        if (duration < 0.01 or duration > 10000 or pitch < 24 or pitch > 95) {
            const problem: []const u8 = if (pitch < 24 or pitch > 95) "音高须为 MIDI 24 至 95" else "时值须为 0.01 至 10000 拍";
            return c.fail(std.fmt.bufPrintSentinel(&buf, "乐谱第 {d} 个音符无法导入，{s}", .{ i + 1, problem }, 0) catch "音符超出歌声支持的范围");
        }
        const row = c.object() orelse return null;
        _ = c.putNumber(row, "beat", c.number(n, "beat"));
        _ = c.putNumber(row, "duration", duration);
        _ = c.putNumber(row, "pitch", pitch);
        _ = c.putNumber(row, "level", fine(0.6 + 0.4 * c.number(n, "velocity") / 96, 0.01));
        c.append(rows, row);
    }
    if (c.count(rows) == 0) return c.fail(if (channel != 0) "这个通道里没有音符" else "乐谱里没有音符");
    const next = c.clone(v) orelse return null;
    c.put(next, "notes", rows);
    _ = c.putNumber(next, "bpm", bpm);
    const tempos = c.get(sheet, "tempos");
    const changes = c.array() orelse return null;
    for (0..c.count(tempos)) |i| {
        const t = c.at(tempos, i);
        const speed = c.number(t, "bpm");
        if (speed < 20 or speed > 400)
            return c.fail(std.fmt.bufPrintSentinel(&buf, "乐谱第 {d} 个变速点超出歌声支持的 20 至 400 BPM", .{i + 1}, 0) catch "变速点超出歌声支持的范围");
        const row = c.object() orelse return null;
        _ = c.putNumber(row, "beat", c.number(t, "beat"));
        _ = c.putNumber(row, "bpm", speed);
        c.append(changes, row);
    }
    c.put(next, "tempos", changes);
    return next;
}

// Preserve endpoints. Add the largest error against the smooth interpolation
// until every sample is within six cents or the note reaches its point limit.
fn simplify(cents: []const f32, keep: *[64]usize) []const usize {
    keep[0] = 0;
    keep[1] = cents.len - 1;
    var used: usize = 2;
    while (used < keep.len) : (used += 1) {
        var worst: f64 = 6;
        var at: usize = 0;
        var slot: usize = 0;
        for (1..used) |k| {
            const a = keep[k - 1];
            const b = keep[k];
            for (a + 1..b) |j| {
                const t = f(j - a) / f(b - a);
                const off = @abs(cents[a] + (cents[b] - cents[a]) * (t * t * (3 - 2 * t)) - cents[j]);
                if (off > worst) {
                    worst = off;
                    at = j;
                    slot = k;
                }
            }
        }
        if (slot == 0) break;
        std.mem.copyBackwards(usize, keep[slot + 1 .. used + 1], keep[slot..used]);
        keep[slot] = at;
    }
    return keep[0..used];
}
fn follow(c: Call, v: V, args: V) !V {
    const when = voice.entry(c, "notes") orelse return c.fail(missing);
    const measure = hearing.pitch(c) orelse return c.fail("缺少歌声或听音引擎");
    const notes = c.get(v, "notes");
    if (c.count(notes) == 0) return c.fail("先写好音符，再跟着人声调");
    const sung = try c.allocator().alloc(voice.Sung, c.count(notes));
    defer c.allocator().free(sung);
    if (when.invoke(voice.Notes, .{ v, sung.ptr, sung.len }) == 0) return c.fail("读不到音符时间");
    var end: f64 = 0;
    for (sung) |note| end = @max(end, note.end);
    var sound: hearing.Samples = .{};
    defer sound.deinit();
    if (hearing.read(c, @intFromFloat(c.number(args, "source")), 0, end + 0.1, .mono, &sound)) |msg| return c.fail(msg);
    const samples = sound.list.items;
    const midi = try c.allocator().alloc(f32, samples.len / 240);
    defer c.allocator().free(midi);
    const sure = try c.allocator().alloc(f32, midi.len);
    defer c.allocator().free(sure);
    if (!c.progress(0.3, "正在量音高")) return c.fail("已取消");
    const steps = measure(samples.ptr, samples.len, 60, 1100, -50, 5, midi.ptr, sure.ptr, midi.len);
    const amount = c.number(args, "amount");
    const shift = c.number(args, "shift");
    const rows = c.clone(notes) orelse return null;
    var changed = false;
    for (sung, 0..) |n, i| {
        if (n.state <= 1) continue;
        const length = n.end - n.start;
        const a: usize = @intFromFloat(@max(0, @ceil((n.start + @min(0.03, length * 0.1)) * 200)));
        const b: usize = @intFromFloat(std.math.clamp((n.end - @min(0.02, length * 0.1)) * 200, 0, f(steps)));
        if (b < a + 4) continue;
        const old = c.at(notes, i);
        const pitch = c.number(old, "pitch");
        const cents = try c.allocator().alloc(f32, b - a);
        defer c.allocator().free(cents);
        var heard: usize = 0;
        var last: f32 = 0;
        for (cents, a..) |*point, j| {
            const d = (midi[j] + shift - pitch) * 100;
            if (midi[j] > 0 and sure[j] > 0.6 and @abs(d) <= 350) {
                last = @floatCast(d);
                if (heard == 0) @memset(cents[0 .. j - a], last);
                heard += 1;
            }
            point.* = last;
        }
        if (heard * 2 < cents.len) continue;
        var keep: [64]usize = undefined;
        const points = c.array() orelse return null;
        for (simplify(cents, &keep)) |at| {
            const p = c.object() orelse return null;
            _ = c.putNumber(p, "at", std.math.clamp(fine((f(a + at) / 200 - n.start) / length, 0.0001), 0, 1));
            _ = c.putNumber(p, "cents", fine(cents[at] * amount, 0.1));
            c.append(points, p);
        }
        const row = c.clone(old) orelse return null;
        c.put(row, "bend", points);
        inline for (.{ "slide", "attack", "tail", "vibrato" }) |key| _ = c.putNumber(row, key, 0);
        c.set(rows, i, row);
        changed = true;
    }
    if (!changed) return c.fail("音符下面没有听到能对上的人声，请检查时间和「先移高」");
    const next = c.clone(v) orelse return null;
    c.put(next, "notes", rows);
    return next;
}
export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c = Call{ .raw = raw };
    if (ct.equal(name, "importBank")) return importBank(c, v, args);
    if (ct.equal(name, "lyrics")) return @import("lyrics.zig").paste(c, v, args);
    if (ct.equal(name, "fromScore")) return fromScore(c, v, args);
    if (ct.equal(name, "follow")) return follow(c, v, args) catch c.fail("内存不足");
    return c.fail("未知的歌声动作");
}
