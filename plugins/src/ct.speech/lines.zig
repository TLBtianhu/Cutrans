//! From sound to caption lines and back: cut long recordings where people
//! pause, break sentences where a reader would, and find a known script in a
//! recording even when the recognizer misheard some of it.
const std = @import("std");
const b = @import("files");
const qwen = @import("qwen.zig");
const ct = @import("cutrans");
const aligner = @import("align.zig");
const vads = @import("vad.zig");
const words = @import("words.zig");
const A = b.A;
const S = b.S;
pub const rate = 48000;

pub const Word = struct { text: S, start: f64, end: f64 };
pub const Line = struct { text: S, start: f64, end: f64, words: []const Word, unsure: bool = false };
pub const Progress = struct {
    context: *anyopaque,
    report: *const fn (*anyopaque, f64, [:0]const u8) bool,
    fn at(p: Progress, x: f64, message: [:0]const u8) !void {
        if (!p.report(p.context, x, message)) return error.Cancelled;
    }
};
pub const Options = struct {
    language: S,
    /// Longest caption, in full-width characters.
    width: usize = 18,
    tidy: bool = true,
    /// Sung words sit under music and hold their vowels. A detector trained
    /// on speech takes most of it for noise, so listen to all of it.
    sung: bool = false,
};
const Chunk = struct { first: usize, last: usize };

/// Group speech into pieces the models handle well. Prefer long pauses.
pub fn chunks(a: A, speech: []const vads.Segment, total: usize, longest: usize) ![]const Chunk {
    var out: std.ArrayList(Chunk) = .empty;
    const all = [_]vads.Segment{.{ .sample = 0, .end = total }};
    const list = if (speech.len == 0) &all else speech;
    for (list) |s| {
        var first = s.sample;
        if (out.getLastOrNull()) |prev| {
            const gap = first -| prev.last;
            const joined = s.end - prev.first;
            // A breath belongs inside a sentence. A real pause ends one once
            // there is enough to give the recognizer some context.
            if (joined <= longest and (gap < rate * 7 / 10 or prev.last - prev.first < rate * 4) and gap < rate * 3 / 2) {
                out.items[out.items.len - 1].last = s.end;
                continue;
            }
        }
        while (s.end - first > longest) {
            try out.append(a, .{ .first = first, .last = first + longest });
            first += longest;
        }
        try out.append(a, .{ .first = first, .last = s.end });
    }
    return out.toOwnedSlice(a);
}

const strong = "。！？!?…";
const weak = "，、；：,;:";
const close = "」』”’）)》】";
fn within(set: S, letter: S) bool {
    return std.mem.find(u8, set, letter) != null;
}
fn columns(text: S) usize {
    var n: usize = 0;
    var it = std.unicode.Utf8View.initUnchecked(text).iterator();
    while (it.nextCodepoint()) |cp| n += if (cp < 0x2e80) 1 else 2;
    return n;
}

fn trimEnd(text: S, tidy: bool) S {
    var out = std.mem.trim(u8, text, " \r\n\t");
    if (!tidy) return out;
    while (out.len != 0) {
        var i = out.len - 1;
        while (i > 0 and out[i] & 0xc0 == 0x80) i -= 1;
        const letter = out[i..];
        // Question marks and exclamation marks carry meaning on screen.
        if (!within("。，、；：,;:", letter) and !b.eq(letter, ".")) break;
        out = std.mem.trim(u8, out[0..i], " ");
    }
    return out;
}

/// Break one aligned passage. `width` counts full-width characters.
pub fn split(a: A, text: S, list: []const aligner.Word, offset: f64, o: Options, out: *std.ArrayList(Line)) !void {
    var begin: usize = 0;
    while (begin < list.len) {
        var stop = begin + 1;
        var best = begin + 1;
        var best_score: f64 = -1;
        while (stop <= list.len) : (stop += 1) {
            const until = if (stop < list.len) list[stop].first else text.len;
            const width = columns(std.mem.trim(u8, text[list[begin].first..until], " ")) / 2;
            if (width > o.width and stop > begin + 1) break;
            const between = text[list[stop - 1].last..until];
            const pause = if (stop < list.len) @as(f64, @floatFromInt(list[stop].sample -| list[stop - 1].end)) / rate else 9;
            var score: f64 = @min(pause, 1) * 3 + @as(f64, @floatFromInt(width)) / @as(f64, @floatFromInt(o.width));
            var it = std.unicode.Utf8View.initUnchecked(between).iterator();
            var ends_here = false;
            while (it.nextCodepointSlice()) |letter| {
                if (within(strong, letter) or b.eq(letter, "\n") or (b.eq(letter, ".") and between.len > 1)) ends_here = true;
                if (within(weak, letter)) score += if (width * 5 >= o.width * 2) 2.5 else 0.6;
            }
            if (ends_here or pause > 0.75) {
                best = stop;
                break;
            }
            // Never cut a Latin word group in the middle without a reason.
            if (score >= best_score) {
                best_score = score;
                best = stop;
            }
            if (stop == list.len) {
                best = stop;
                break;
            }
        }
        const until = if (best < list.len) list[best].first else text.len;
        const from = if (begin == 0) 0 else list[begin].first;
        const line = trimEnd(text[from..until], o.tidy);
        if (line.len != 0) {
            const spoken = try a.alloc(Word, best - begin);
            var unsure = false;
            for (spoken, list[begin..best]) |*w, src| {
                w.* = .{ .text = try a.dupe(u8, text[src.first..src.last]), .start = offset + seconds(src.sample), .end = offset + seconds(src.end) };
                unsure = unsure or src.unstable;
            }
            try out.append(a, .{ .text = try a.dupe(u8, line), .start = spoken[0].start, .end = spoken[spoken.len - 1].end, .words = spoken, .unsure = unsure });
        }
        begin = best;
    }
}
fn seconds(n: usize) f64 {
    return @as(f64, @floatFromInt(n)) / rate;
}

/// Give every line time to be read without running into the next one.
pub fn settle(list: []Line) void {
    for (list, 0..) |*line, i| {
        const next = if (i + 1 < list.len) list[i + 1].start else std.math.inf(f64);
        if (i > 0) line.start = @max(line.start, list[i - 1].end);
        line.end = @max(line.end + 0.12, line.start + 0.6);
        line.end = @max(@min(line.end, next), line.start + 0.02);
        line.start = @round(line.start * 1000) / 1000;
        line.end = @max(line.start + 0.002, @round(line.end * 1000) / 1000);
    }
}

fn speechIn(call: *ct.CT, a: A, dir: S, pcm: []const f32) ![]const vads.Segment {
    const Detector = @import("runtime.zig").Table(vads.Vad, "silero-vad/1");
    const vad = Detector.open(call, dir) catch |err| switch (err) {
        error.Cancelled => return err,
        else => return &.{},
    };
    defer vad.close();
    return vad.value.data.detect(a, pcm);
}

pub fn transcribe(call: *ct.CT, a: A, dir: S, pcm: []const f32, offset: f64, o: Options, progress: Progress) ![]Line {
    try progress.at(0.02, "正在找出有人说话的地方");
    // Qwen skips an entirely silent input. Make that decision before
    // constructing the detector, recognizer or tokenizer as well.
    for (pcm) |sample| {
        if (sample != 0) break;
    } else return &.{};
    const parts = try chunks(a, if (o.sung) &.{} else try speechIn(call, a, dir, pcm), pcm.len, if (o.sung) 20 * rate else 24 * rate);
    try progress.at(0.05, "正在载入识别模型");
    const texts = try a.alloc(S, parts.len);
    {
        const path = try std.fs.path.join(a, &.{ dir, "Qwen3-ASR-1.7B-8bit" });
        var engine = try qwen.Engine.init(call, a, path);
        defer engine.deinit();
        for (parts, texts, 0..) |part, *text, i| {
            const at = @as(f64, @floatFromInt(i)) / @as(f64, @floatFromInt(parts.len));
            try progress.at(0.08 + 0.6 * at, try std.fmt.allocPrintSentinel(a, "正在识别第 {d} 段，共 {d} 段", .{ i + 1, parts.len }, 0));
            text.* = engine.transcribe(a, pcm[part.first..part.last], o.language) catch |err| switch (err) {
                error.TranscriptTooLong => "",
                else => return err,
            };
        }
    }
    for (texts) |text| {
        if (text.len != 0) break;
    } else return &.{};
    try progress.at(0.7, "正在载入对齐模型");
    var out: std.ArrayList(Line) = .empty;
    var engine = try aligner.Engine.init(call, a, dir);
    defer engine.deinit();
    for (parts, texts, 0..) |part, text, i| {
        const at = @as(f64, @floatFromInt(i)) / @as(f64, @floatFromInt(parts.len));
        try progress.at(0.72 + 0.26 * at, try std.fmt.allocPrintSentinel(a, "正在对齐第 {d} 段，共 {d} 段", .{ i + 1, parts.len }, 0));
        if (text.len == 0) continue;
        const list = try engine.alignWords(a, pcm[part.first..part.last], text, o.language);
        try split(a, text, list, offset + seconds(part.first), o, &out);
    }
    settle(out.items);
    return out.toOwnedSlice(a);
}

const Letter = struct { cp: u21, start: f64 = 0, end: f64 = 0, line: u32 = 0 };
fn fold(cp: u21) u21 {
    if (cp >= 'A' and cp <= 'Z') return cp + 32;
    if (cp >= 0xff01 and cp <= 0xff5e) return fold(cp - 0xfee0);
    return cp;
}
fn letters(a: A, out: *std.ArrayList(Letter), text: S, line: u32, start: f64, end: f64) !void {
    const first = out.items.len;
    var it = std.unicode.Utf8View.initUnchecked(text).iterator();
    while (it.nextCodepoint()) |cp| if (words.keep(cp)) try out.append(a, .{ .cp = fold(cp), .line = line });
    const n = out.items.len - first;
    for (out.items[first..], 0..) |*l, i| {
        l.start = start + (end - start) * @as(f64, @floatFromInt(i)) / @as(f64, @floatFromInt(n));
        l.end = start + (end - start) * @as(f64, @floatFromInt(i + 1)) / @as(f64, @floatFromInt(n));
    }
}

/// Where each script line was heard. Null for lines nobody said.
const Heard = struct { start: f64 = std.math.inf(f64), end: f64 = -std.math.inf(f64), hits: usize = 0, size: usize = 0 };
fn locate(a: A, script: []const Letter, heard: []const Letter, count: usize) ![]Heard {
    const n = script.len;
    const m = heard.len;
    if (n * m > 400_000_000) return error.ScriptTooLong;
    const step = try a.alloc(u8, (n + 1) * (m + 1));
    defer a.free(step);
    const prev = try a.alloc(i32, m + 1);
    const row = try a.alloc(i32, m + 1);
    for (prev, 0..) |*x, k| x.* = -@as(i32, @intCast(k));
    @memset(step[0 .. m + 1], 2);
    for (1..n + 1) |i| {
        row[0] = -@as(i32, @intCast(i));
        step[i * (m + 1)] = 1;
        for (1..m + 1) |k| {
            const same = script[i - 1].cp == heard[k - 1].cp;
            var best = prev[k - 1] + @as(i32, if (same) 3 else -2);
            var from: u8 = 0;
            if (prev[k] - 1 > best) {
                best = prev[k] - 1;
                from = 1;
            }
            if (row[k - 1] - 1 > best) {
                best = row[k - 1] - 1;
                from = 2;
            }
            row[k] = best;
            step[i * (m + 1) + k] = from;
        }
        @memcpy(prev, row);
    }
    const out = try a.alloc(Heard, count);
    @memset(out, .{});
    for (script) |l| out[l.line].size += 1;
    var i = n;
    var k = m;
    while (i > 0 and k > 0) switch (step[i * (m + 1) + k]) {
        0 => {
            i -= 1;
            k -= 1;
            if (script[i].cp == heard[k].cp) {
                const h = &out[script[i].line];
                h.start = @min(h.start, heard[k].start);
                h.end = @max(h.end, heard[k].end);
                h.hits += 1;
            }
        },
        1 => i -= 1,
        else => k -= 1,
    };
    return out;
}

/// Time a script that is already written. Returns one entry per input line.
const Timer = struct {
    a: A,
    engine: *aligner.Engine,
    pcm: []const f32,
    language: S,
    out: []Line,

    /// Give every word of these lines its time. They end before `after`.
    fn time(t: Timer, group: []const usize, after: f64) !void {
        const out = t.out;
        const first = group[0];
        const last = group[group.len - 1];
        const before = if (first > 0) out[first - 1].end else 0;
        const open = if (first > 0 and out[first - 1].unsure) out[first].start - 0.35 else @max(before, out[first].start - 0.35);
        const from: usize = @intFromFloat(@max(0, open) * rate);
        const to: usize = @min(t.pcm.len, @as(usize, @intFromFloat(@max(out[last].end + 0.05, @min(after, out[last].end + 0.5)) * rate)));
        if (to <= from + rate / 10) return;
        var text: std.ArrayList(u8) = .empty;
        const bounds = try t.a.alloc(usize, group.len + 1);
        for (group, 0..) |i, n| {
            bounds[n] = text.items.len;
            try text.appendSlice(t.a, out[i].text);
            try text.append(t.a, '\n');
        }
        bounds[group.len] = text.items.len;
        const list = t.engine.alignWords(t.a, t.pcm[from..to], text.items, t.language) catch |err| switch (err) {
            error.UnstableAlignment, error.SplitLongSentence, error.NoSpeech, error.AlignmentFailed => return,
            else => return err,
        };
        for (group, 0..) |i, n| {
            var spoken: std.ArrayList(Word) = .empty;
            for (list) |w| if (w.first >= bounds[n] and w.first < bounds[n + 1]) try spoken.append(t.a, .{
                .text = try t.a.dupe(u8, text.items[w.first..w.last]),
                .start = seconds(from + w.sample),
                .end = seconds(from + w.end),
            });
            if (spoken.items.len == 0) continue;
            out[i].words = spoken.items;
            out[i].start = spoken.items[0].start;
            out[i].end = spoken.items[spoken.items.len - 1].end;
        }
    }
};
pub fn follow(call: *ct.CT, a: A, dir: S, pcm: []const f32, offset: f64, script: []const S, o: Options, progress: Progress) ![]Line {
    const rough = try transcribe(call, a, dir, pcm, 0, .{ .language = o.language, .width = 1000, .tidy = false, .sung = o.sung }, .{
        .context = @constCast(&progress),
        .report = struct {
            fn part(raw: *anyopaque, x: f64, message: [:0]const u8) bool {
                const outer: *const Progress = @ptrCast(@alignCast(raw));
                return outer.report(outer.context, x * 0.7, message);
            }
        }.part,
    });
    var spoken: std.ArrayList(Letter) = .empty;
    for (rough) |line| for (line.words) |w| try letters(a, &spoken, w.text, 0, w.start, w.end);
    var wanted: std.ArrayList(Letter) = .empty;
    for (script, 0..) |text, i| try letters(a, &wanted, text, @intCast(i), 0, 0);
    if (spoken.items.len == 0) return error.NothingHeard;
    if (wanted.items.len == 0) return error.EmptyScript;
    try progress.at(0.72, "正在把文稿和声音对上");
    const places = try locate(a, wanted.items, spoken.items, script.len);
    const out = try a.alloc(Line, script.len);
    // Lines that were not recognized well sit between their neighbours.
    var last: f64 = 0;
    for (places, 0..) |*p, i| {
        const sure = p.hits * 10 >= p.size * 3 and p.hits != 0;
        if (!sure) {
            var next = seconds(pcm.len);
            var gap: usize = 1;
            for (places[i + 1 ..]) |q| {
                if (q.hits * 10 >= q.size * 3 and q.hits != 0) {
                    next = q.start;
                    break;
                }
                gap += 1;
            }
            p.start = last;
            p.end = last + @max(0.02, @min((next - last) / @as(f64, @floatFromInt(gap)), 0.4 * @as(f64, @floatFromInt(@max(4, p.size)))));
        }
        last = @max(last, p.end);
        out[i] = .{ .text = script[i], .start = p.start, .end = p.end, .words = &.{}, .unsure = !sure };
    }
    var engine = try aligner.Engine.init(call, a, dir);
    defer engine.deinit();
    const timer = Timer{ .a = a, .engine = &engine, .pcm = pcm, .language = o.language, .out = out };
    // The aligner finds a place for every word it is given. A line nobody says
    // would take the beginning of the next one, so it waits for what is left.
    var group: std.ArrayList(usize) = .empty;
    for (0..out.len + 1) |i| {
        const joins = i < out.len and !out[i].unsure and (group.items.len == 0 or blk: {
            // Neighbouring lines together give the aligner enough context.
            const last_line = out[group.items[group.items.len - 1]];
            break :blk out[i].end - out[group.items[0]].start < 20 and out[i].start - last_line.end < 1.2;
        });
        if (joins) {
            try group.append(a, i);
            continue;
        }
        if (i < out.len and out[i].unsure) continue;
        try progress.at(0.75 + 0.2 * @as(f64, @floatFromInt(i)) / @as(f64, @floatFromInt(out.len + 1)), "正在逐字对齐");
        if (group.items.len > 0) try timer.time(group.items, if (i < out.len) out[i].start else seconds(pcm.len));
        group.clearRetainingCapacity();
        if (i < out.len) try group.append(a, i);
    }
    try progress.at(0.96, "正在逐字对齐");
    for (out, places, 0..) |*line, p, i| if (line.unsure) {
        const before = if (i > 0) out[i - 1].end else 0;
        var after = seconds(pcm.len);
        for (out[i + 1 ..]) |q| if (!q.unsure) {
            after = q.start;
            break;
        };
        line.start = before;
        line.end = @max(before + 0.02, @min(after, before + 0.4 * @as(f64, @floatFromInt(@max(4, p.size)))));
        // Seven letters a second is fast speech. Less room means silence.
        if (after - before > @as(f64, @floatFromInt(p.size)) / 7.0) try timer.time(&.{i}, after);
    };
    settle(out);
    for (out) |*line| {
        line.start += offset;
        line.end += offset;
        const list = try a.dupe(Word, line.words);
        for (list) |*w| {
            w.start += offset;
            w.end += offset;
        }
        line.words = list;
    }
    return out;
}

test "a pause ends a caption and a comma splits a long one" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const text = "今天的风很大，浪也很高。我们先去灯塔，再沿着沙滩走回来";
    const spans = try words.split(a, text, "zh");
    const list = try a.alloc(aligner.Word, spans.len);
    for (list, spans, 0..) |*w, s, i| w.* = .{ .first = s.first, .last = s.last, .sample = i * 12000, .end = i * 12000 + 11000, .unstable = false, .short = false };
    var out: std.ArrayList(Line) = .empty;
    try split(a, text, list, 2, .{ .language = "zh", .width = 12 }, &out);
    settle(out.items);
    try std.testing.expectEqualStrings("今天的风很大，浪也很高", out.items[0].text);
    try std.testing.expectEqualStrings("我们先去灯塔", out.items[1].text);
    try std.testing.expectEqual(2, out.items[0].start);
    try std.testing.expectEqual(3, out.items.len);
}

test "a script is found around words the recognizer missed" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var script: std.ArrayList(Letter) = .empty;
    try letters(a, &script, "欢迎来到海边", 0, 0, 0);
    try letters(a, &script, "没人说过这句", 1, 0, 0);
    try letters(a, &script, "浪也很高", 2, 0, 0);
    var heard: std.ArrayList(Letter) = .empty;
    try letters(a, &heard, "欢迎来到海变", 0, 1, 4);
    try letters(a, &heard, "浪也很高", 0, 6, 8);
    const out = try locate(a, script.items, heard.items, 3);
    try std.testing.expectEqual(1, out[0].start);
    try std.testing.expectEqual(5, out[0].hits);
    try std.testing.expectEqual(0, out[1].hits);
    try std.testing.expectEqual(6, out[2].start);
}
