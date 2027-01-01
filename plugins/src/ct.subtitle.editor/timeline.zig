const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const Call = ct.Call;
const S = []const u8;
const heap = std.heap.c_allocator;
const caption = @import("caption");
const g = caption.graphics;
const f = caption.f;
const active = caption.active;
const text = caption.text;
const shift = @import("shift");
const Grid = shift.Grid;
const hearing = @import("hearing");

/// The subtitle bitmap and its handles both use original pixels.
pub fn pixelAxis(plot: ct.Canvas.Plot, scale: f64) ct.Canvas.Axis {
    var axis = plot.axis().?;
    axis.start *= scale;
    axis.end *= scale;
    return axis;
}
pub fn trackY(row: usize) f64 {
    return if (row != 0) 0.045 else 0.15;
}

/// The bitmap backend draws in device pixels, bottom up. The editor consumes
/// top-down pixels. Both picking and target reporting use these same edges.
pub const Handles = struct {
    left: f64,
    right: f64,
    body_left: f64,
    body_right: f64,

    pub fn init(c: Call, item: V, axis: ct.Canvas.Axis) Handles {
        const a = axis.map(c.number(item, "start"));
        const b = axis.map(c.number(item, "end"));
        const pad = @min(5 * c.scale(), (b - a) / 4);
        return .{
            .left = a,
            .right = b,
            .body_left = if (a >= axis.start) a + pad else axis.start,
            .body_right = if (b <= axis.end) b - pad else axis.end,
        };
    }

    fn report(self: Handles, targets: ct.Canvas.Targets, axis: ct.Canvas.Axis, row: usize, item: V, group: bool) bool {
        const c = targets.call;
        const proposal = row == 1;
        const id = c.text(c.get(item, "$id")) orelse return false;
        const caption_y = targets.height * (1 - trackY(row) - 0.08);
        const name: ct.String = if (proposal) "suggestions" else "cues";
        const left = @max(self.left, axis.start);
        const right = @min(self.right, axis.end);
        const part = [_]f64{ left, std.math.clamp(self.body_left, left, right), std.math.clamp(self.body_right, left, right), right };
        const body_label: ct.String = if (proposal) "选中对应原句" else if (group) "平移整段" else "平移本句";
        const label_names = [_]ct.String{ "修剪开始", body_label, "修剪结束" };
        for (0..3) |i| {
            const a = part[i];
            const b = part[i + 1];
            const mid = a + (b - a) / 2;
            if (!(a < mid and mid < b)) continue;
            const field: ct.String = if (i == 2) "end" else "start";
            var buf: [144]u8 = undefined;
            const key = std.fmt.bufPrintSentinel(&buf, "/{s}/@{s}{s}", .{ name, id, if (i == 0) "/start" else if (i == 2) "/end" else "" }, 0) catch return false;
            if (!targets.add(.{
                .key = key.ptr,
                .action = if (i != 1) "trim" else if (proposal) "select" else "move",
                .label = label_names[i],
                .value = c.get(item, field),
                .unit = "s",
                .rect = .{ .x = a, .y = caption_y, .w = b - a, .h = targets.height * 0.08 },
            })) return false;
        }
        return true;
    }
};

const font = "PingFangSC-Medium";

fn header(c: Call, ctx: g.Context, w: f64, h: f64, unit: f64, t: f64, view: V, suggested: bool, cues: V, selected: ?shift.Range, pending: usize, grid: Grid) void {
    var preview = g.StatusRow{ .ctx = ctx, .font = font, .left = w * 0.035, .right = w * 0.965, .baseline = h * 0.91, .unit = unit };
    var review = preview;
    review.baseline = h * 0.83;
    var full: [128]u8 = undefined;
    var short: [64]u8 = undefined;
    // A fractional second or beat division must never lose its last digit.
    const seconds = std.fmt.bufPrint(&short, "{d:.3} s", .{t}) catch "";
    const title = std.fmt.bufPrint(&full, "{s}  {s}", .{ if (suggested) @as(S, "建议预览") else "原稿预览", seconds }) catch "";
    preview.place(.left, 14, if (suggested) 0x72e6cc else 0xffc875, &.{ title, seconds });
    if (selected) |range| {
        const count = std.fmt.bufPrint(&short, "已选 {d} 句", .{range.last - range.first + 1}) catch "";
        const info = std.fmt.bufPrint(&full, "{s}   {d:.3} – {d:.3} s", .{
            count, c.number(c.at(cues, range.first), "start"), c.number(c.at(cues, range.last), "end"),
        }) catch "";
        preview.place(.right, 11, 0xffc875, &.{ info, count });
    }
    if (grid.visible or grid.snap_enabled) {
        const anchor: S = if (!grid.snap_enabled) "仅显示" else if (c.matches(view, "snapPoint", "end")) "吸附末句结束" else "吸附首句开始";
        var part: [32]u8 = undefined;
        const division = std.fmt.bufPrint(&part, "{d} 等分", .{grid.division}) catch "";
        const mode = std.fmt.bufPrint(&full, "{s}  ·  {d} BPM  ·  {s}", .{ anchor, @round(grid.bpm * 100) / 100, division }) catch "";
        const compact = std.fmt.bufPrint(&short, "{s}  ·  {s}", .{ anchor, division }) catch "";
        review.place(.right, 11, if (grid.snap_enabled) 0x72e6cc else 0xb2c9df, &.{ mode, compact, anchor, division });
    }
    if (pending != 0) {
        const count = std.fmt.bufPrint(&full, "待复核 {d} / {d} 句", .{ pending, c.count(cues) }) catch "";
        const remaining = std.fmt.bufPrint(&short, "待复核 {d} 句", .{pending}) catch "";
        review.place(.left, 11, 0xb2c9df, &.{ count, remaining });
    }
}

// Fixed track names must stay whole. In a slim gutter first use the
// shorter wording, then allow a smaller size with equal side bearings.
fn trackName(ctx: g.Context, names: []const S, end: f64, y: f64, unit: f64, size: f64, color: u32) void {
    const inset = end * (0.035 / 0.125);
    if (g.Line.choose(font, names, size * unit, end - inset - 2 * unit)) |line| {
        defer line.deinit();
        line.draw(ctx, inset, y, color, 1, 0);
    } else if (g.Line.choose(font, names, 11 * unit, end - 2 * unit)) |line| {
        defer line.deinit();
        line.draw(ctx, (end - line.width) / 2, y, color, 1, 0);
    }
}

fn timeline(c: Call, v: V, ctx: g.Context, w: f64, h: f64, t: f64, view: V, suggested: bool, targets: ct.Canvas.Targets, plot: ct.Canvas.Plot) bool {
    const axis = pixelAxis(plot, c.scale());
    const span = plot.b - plot.a;
    const cues = c.get(v, "cues");
    const selected = shift.Range.from(c, cues, view);
    const grid = Grid.fromView(c, view);
    const ui = ct.abi.ct_ink(c.raw);
    const start = plot.a;
    const x0 = axis.start;
    const width = axis.end - axis.start;
    const px = width / span;
    const unit = @min(h / 240, @max(@min(w / 640, h / 360), 0.82 * c.scale()));
    g.box(ctx, 0, 0, w, h, ui.background, 1);
    g.box(ctx, 0, h * 0.5, w, h * 0.5, 0x1b3045, 1);
    var buf: [100]u8 = undefined;
    const pending = c.count(c.get(v, "suggestions"));
    header(c, ctx, w, h, unit, t, view, suggested, cues, selected, pending, grid);
    var keys: std.StringHashMapUnmanaged(void) = .empty;
    defer keys.deinit(heap);
    if (selected) |range| {
        if (pending != 0) {
            for (range.first..range.last + 1) |i|
                keys.put(heap, c.slice(c.get(c.at(cues, i), "$id")) orelse return false, {}) catch return false;
        }
    }
    if (grid.visible) {
        trackName(ctx, &.{ "小节·拍", "节拍" }, x0, h * 0.42, unit, 11, ui.muted);
        var ticks = grid.ticks(start, start + span, width / c.scale());
        const beat_width = px * 60 / grid.bpm;
        var next_label = x0;
        while (ticks.next()) |tick| {
            const x = axis.map(tick.time);
            const ink = if (tick.major) ui.accent else ui.muted;
            g.box(ctx, x, h * 0.045, if (tick.major) 1.5 * unit else unit, h * 0.35, ink, if (tick.major) 0.72 else if (tick.sub) 0.15 else 0.35);
            if (tick.sub or x < next_label or (!tick.major and beat_width < 38 * unit)) continue;
            const name = std.fmt.bufPrint(&buf, "{d}·{d}", .{ tick.bar, tick.beat }) catch "";
            const limit = if (tick.major) w else @min(w, axis.map(grid.time(f(tick.bar) * f(grid.beats_per_bar))) - 6 * unit);
            const line = g.Line.choose(font, &.{name}, 11 * unit, limit - x) orelse continue;
            defer line.deinit();
            line.draw(ctx, x, h * 0.42, ink, 1, 0);
            next_label = x + line.width + 6 * unit;
        }
    } else {
        const spacing = span * @min(1, 64 * unit / width);
        const base = std.math.pow(f64, 10, @floor(@log10(spacing)));
        const stride = base * @ceil(spacing / base);
        const first = @ceil(start / stride);
        for (0..@as(usize, @intFromFloat(@ceil(span / stride)))) |i| {
            const tick = (first + f(i)) * stride;
            if (tick >= start + span) break;
            const x = axis.map(tick);
            g.box(ctx, x, h * 0.05, unit, h * 0.34, ui.line, 1);
            const name = std.fmt.bufPrint(&buf, "{d} s", .{@round(tick * 1e7) / 1e7}) catch "";
            const line = g.Line.choose(font, &.{name}, 11 * unit, @min(w - x, px * stride - 6 * unit)) orelse continue;
            defer line.deinit();
            line.draw(ctx, x, h * 0.42, ui.muted, 1, 0);
        }
    }
    trackName(ctx, &.{"波形"}, x0, h * 0.323, unit, 13, ui.muted);
    var env: [2000]f32 = @splat(0);
    const audio: u64 = @intFromFloat(c.number(v, "audio"));
    g.box(ctx, x0, h * 0.33, width, unit, ui.muted, 0.5);
    // Bound upstream PCM work by the editor preview budget. Do not stretch a
    // short prefix over the whole page when an overview spans many minutes.
    const cells: usize = @intFromFloat(@ceil(100 * span));
    const samples = env[0..if (audio == 0 or cells > env.len) 0 else cells];
    if (audio != 0 and cells > env.len) {
        if (g.Line.choose(font, &.{ "放大至 20 秒内查看波形", "放大至 20 秒内" }, 11 * unit, width - 4 * unit)) |line| {
            defer line.deinit();
            line.draw(ctx, x0 + 4 * unit, h * 0.34, ui.muted, 1, 0);
        }
    } else if (audio != 0 and !hearing.levels(c, audio, start, samples)) return false;
    for (samples, 0..) |value, i| {
        const dy = @min(1, @sqrt(@as(f64, value))) * 0.063 * h;
        const left = px * f(i) / 100;
        g.box(ctx, x0 + left, h * 0.33 - dy, @min(width - left, px / 100 + 0.2), 2 * dy, ui.text, 0.86);
    }
    for (0..2) |row| {
        const color = if (row == 1) ui.accent else ui.selected;
        const list = c.get(v, if (row == 1) "suggestions" else "cues");
        const y = h * trackY(row);
        trackName(ctx, &.{if (row == 1) "建议" else "原稿"}, x0, y + h * 0.025, unit, 13, color);
        for (0..c.count(list)) |i| {
            const item = c.at(list, i);
            const begin = c.number(item, "start");
            const end = c.number(item, "end");
            if (begin >= start + span) break;
            if (end <= start) continue;
            const handles = Handles.init(c, item, axis);
            const x = @max(axis.start, handles.left);
            const len = @min(axis.end, handles.right) - x;
            if (len <= 0) continue;
            const picked = if (row == 1) keys.contains(c.slice(c.get(item, "cue")) orelse "") else selected != null and selected.?.contains(i);
            const group = row == 0 and picked and selected.?.first != selected.?.last;
            if (!handles.report(targets, axis, row, item, group)) return false;
            g.box(ctx, x, y, len, h * 0.08, color, if (picked) 0.35 else 0.17);
            if (picked) g.box(ctx, x, y, len, 2 * unit, color, 1);
            const cap = @min(len, 2 * unit);
            if (begin >= start) g.box(ctx, x, y, cap, h * 0.08, color, 1);
            if (end <= start + span) g.box(ctx, x + len - cap, y, cap, h * 0.08, color, 1);
            if (len > 14 * unit) {
                const s = heap.dupe(u8, text(c, item)) catch return false;
                defer heap.free(s);
                for (s) |*ch| if (ch.* == '\n') {
                    ch.* = ' ';
                };
                _ = g.label(ctx, font, s, x + 4 * unit, y + h * 0.025, @min(13 * unit, len - 8 * unit), color, 1, len - 8 * unit);
            }
        }
    }
    if (t >= start and t < start + span)
        g.box(ctx, axis.map(t), h * 0.03, 2 * unit, h * 0.37, ui.@"error", 1);
    return true;
}
pub fn paint(c: Call, v: V, view: V) V {
    const w = c.number(c.request(), "width");
    const h = c.number(c.request(), "height");
    if (!(w >= 1 and h >= 1 and w * h <= 0x1p51)) return c.fail("字幕图像尺寸无效");
    const width: usize = @intFromFloat(w);
    const height: usize = @intFromFloat(h);
    const t = c.number(c.request(), "t");
    const suggested = c.number(view, "suggested") != 0 and c.count(c.get(v, "suggestions")) > 0;
    const proposals = c.get(v, "suggestions");
    const original = active(c, c.get(v, "cues"), t);
    const cue = if (!suggested) original else active(c, proposals, t) orelse blk: {
        // A manually timed cue with no pending proposal remains visible.
        if (original == null) break :blk null;
        const key = c.slice(c.get(original, "$id")) orelse return null;
        for (0..c.count(proposals)) |i|
            if (c.matches(c.at(proposals, i), "cue", key)) break :blk null;
        break :blk original;
    };
    const out = c.buffer(width * height * 4) orelse return c.fail("分配字幕帧失败");
    const targets = ct.Canvas.Targets{ .call = c, .rows = c.array() orelse return null, .image = out.value, .scale = 1, .width = w, .height = h };
    const visible = ct.Canvas.TimeRange.read(c, c.get(view, "range"));
    const k = c.scale();
    const plot = ct.Canvas.Plot{
        .rect = .{ .x = w * 0.125 / k, .y = h * 0.5 / k, .w = w * 0.84 / k, .h = h * 0.47 / k },
        .a = visible.first,
        .b = visible.first + visible.span,
    };
    {
        const ctx = g.bitmap(out.bytes, width, height, true) orelse return c.fail("创建字幕画布失败");
        defer g.release(ctx);
        if (!timeline(c, v, ctx, w, h, t, view, suggested, targets, plot)) return c.fail("无法绘制校对时间轴，请检查音频波形和字幕目标");
        if (cue != null) caption.caption(c, v, ctx, cue, t, w, h, true) catch return c.fail("字幕文字排版失败");
    }
    return targets.withPlot(plot);
}
