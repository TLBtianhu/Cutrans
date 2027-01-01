//! The overview editor reads one preview. The inspector timeline only needs
//! clip metadata and format names, never a second upstream media sample.
const std = @import("std");
const ct = @import("cutrans");
const edit = @import("clips");
const Grid = edit.Grid;
const Canvas = if (@import("builtin").os.tag == .macos) @import("platform/coretext.zig") else @import("platform/bitmap.zig");
const f = edit.f;
const Call = ct.Call;
const V = ct.Value;
const Target = ct.Canvas.Target;
const Targets = ct.Canvas.Targets;
const draw_error = "时间线文字绘制失败，请检查字体和文本绘制组件";

fn timelineOnly(c: Call) bool {
    return ct.equal(c.editor() orelse return false, "ct.edit.editor/timeline");
}

const Tool = enum {
    split,
    move,
    select,

    fn read(c: Call, view: V) Tool {
        if (c.matches(view, "tool", "选择")) return .select;
        return if (c.matches(view, "tool", "移动")) .move else .split;
    }
};

const Layout = struct {
    w: f64,
    h: f64,
    k: f64,
    rail: f64,
    top: f64,
    row: f64,
    size: f64,
    bar: f64,
    start: f64,
    visible: f64,
    seconds_per_pixel: f64,
    fn axis(l: Layout) ct.Canvas.Axis {
        return .{ .a = l.start, .b = l.start + l.visible, .start = l.rail, .end = l.w };
    }

    // Both the drawing backend and pointer events use original image pixels.
    fn plot(l: Layout, c: Call) V {
        const time = l.axis();
        const y = l.top - l.bar;
        const result = c.object() orelse return null;
        if (!c.putText(result, "mapping", "linear") or
            !c.putNumber(result, "x", time.start) or !c.putNumber(result, "w", time.end - time.start) or
            !c.putNumber(result, "y", y) or !c.putNumber(result, "h", l.h - y) or
            !c.putNumber(result, "a", time.a) or !c.putNumber(result, "b", time.b)) return null;
        return result;
    }

    fn init(c: Call, v: V, view: V, w: f64, h: f64) Layout {
        const tracks = f(c.count(c.get(v, "tracks")));
        var top = h * @max(0.30, @min(0.68, 1 - tracks * 0.10));
        var rail = w * 0.14;
        var size = @max(9, @min(17, @min(w / 52, h / 27)));
        const only = timelineOnly(c);
        var bar = @min(size * 2.2, top * 0.38);
        if (only) {
            size = @max(10, @min(21, w / 36));
            bar = @min(size * 2.2, h * 0.28);
            top = bar;
        }
        const scale = @max(1, c.scale());
        if (scale > 1) {
            size = @max(size, 11 * scale);
            if (only) {
                size = 11 * scale;
                bar = @min(24 * scale, h * 0.28);
                top = bar;
            } else bar = @min(size * 2.2, top * 0.38);
        }
        // Keep a stable rail as the playhead passes another decimal place.
        rail = @max(rail, @min(w * 0.32, size * 6.1 + 10 * scale));
        const range = ct.Canvas.TimeRange.read(c, c.get(view, "range"));
        const visible = range.span;
        const start = range.first;
        return .{ .w = w, .h = h, .k = scale, .rail = rail, .top = top, .row = (h - top) / @max(1, tracks), .size = size, .bar = bar, .start = start, .visible = visible, .seconds_per_pixel = visible / (w - rail) };
    }
};

fn ruler(dc: Canvas, l: Layout, t: f64, ui: ct.Canvas.Ink, grid: Grid) bool {
    const axis = l.axis();
    const k = l.k;
    dc.rect(0, l.top - l.bar, l.w, l.bar, ui.control);
    var buf: [64]u8 = undefined;
    const room = l.rail - 9 * k;
    const mid = l.top - l.bar * 0.52;
    const now = std.fmt.bufPrint(&buf, "{d:.3} s", .{t}) catch return false;
    const time_width = f(now.len) * l.size * 0.58;
    if (grid.snap_enabled) dc.rect(0, l.top - l.bar, 3 * k, l.bar, ui.accent);
    // A label in the first track's hit rectangle would act like a track name.
    // Keep time on the ruler itself and omit secondary text before shortening it.
    if (room >= time_width) {
        if (!dc.label(7 * k, mid, room, ui.selected, now)) return false;
        if (grid.visible and room >= time_width + 2.5 * l.size) {
            if (!dc.label(l.rail - 2.3 * l.size, mid, 2.2 * l.size, ui.accent, if (grid.snap_enabled) "吸附" else "节拍")) return false;
        }
    } else {
        const short = std.fmt.bufPrint(&buf, "{d}s", .{@round(t * 1000) / 1000}) catch return false;
        if (room >= f(short.len) * l.size * 0.56 and !dc.label(7 * k, mid, room, ui.selected, short)) return false;
    }
    if (grid.visible) {
        // A beat between bars must leave space for the next downbeat.
        // Keep every tick even when there is no room for its label.
        var ticks = grid.ticks(l.start, l.start + l.visible, (l.w - l.rail) / k);
        var next = l.rail;
        while (ticks.next()) |tick| {
            const x = axis.map(tick.time);
            const height: f64 = if (tick.major) 9 else if (tick.sub) 3 else 6;
            const color = if (tick.major) ui.accent else ui.major;
            dc.rect(x, l.top - height * k, k, height * k, color);
            if (tick.sub or x < next) continue;
            const caption = std.fmt.bufPrint(&buf, "{d}·{d}", .{ tick.bar, tick.beat }) catch return false;
            const width = f(caption.len) * l.size * 0.60;
            if (x + 4 * k + width > l.w) continue;
            if (!tick.major) {
                const next_bar = grid.time(f(tick.bar) * f(grid.beats_per_bar));
                if (x + 8 * k + width > axis.map(next_bar)) continue;
            }
            if (!dc.label(x + 4 * k, l.top - l.bar * 0.56, width, if (tick.major) ui.accent else ui.muted, caption)) return false;
            next = x + 8 * k + width;
        }
        return true;
    }
    const spacing = l.size * 4.6 * l.seconds_per_pixel;
    const unit = std.math.pow(f64, 10, @floor(@log10(spacing)));
    const factor: f64 = if (spacing <= unit) 1 else if (spacing <= 2 * unit) 2 else if (spacing <= 5 * unit) 5 else 10;
    const step = unit * factor;
    const dx = step / l.seconds_per_pixel;
    var next_label = l.rail - 0.001;
    var i = @floor(l.start / step);
    while (true) : (i += 1) {
        const x = axis.map(i * step);
        if (x >= l.w) break;
        if (x >= l.rail - 0.001) {
            dc.rect(x, l.top - 7 * k, k, 7 * k, ui.major);
            const tick = std.fmt.bufPrint(&buf, "{d}", .{@round(i * step * 1e8) / 1e8}) catch return false;
            const width = @max(l.size, f(tick.len) * l.size * 0.6);
            if (x >= next_label and x + width + 5 * k <= l.w) {
                if (!dc.label(x + 4 * k, l.top - l.bar * 0.56, width, ui.muted, tick)) return false;
                next_label = x + width + 8 * k;
            }
        }
        for (1..5) |j| {
            const minor = x + dx * f(j) / 5;
            if (minor >= l.rail and minor < l.w) dc.rect(minor, l.top - 4 * k, k, 4 * k, ui.major);
        }
    }
    return true;
}

fn guides(dc: Canvas, l: Layout, ui: ct.Canvas.Ink, grid: Grid) void {
    const axis = l.axis();
    var ticks = grid.ticks(l.start, l.start + l.visible, (l.w - l.rail) / l.k);
    while (ticks.next()) |tick| {
        const x = axis.map(tick.time);
        const right = x + l.k;
        dc.polygon(&.{
            .{ .x = x, .y = l.top },   .{ .x = right, .y = l.top },
            .{ .x = right, .y = l.h }, .{ .x = x, .y = l.h },
        }, if (tick.major) ui.accent else ui.major, if (tick.major) 0.70 else if (tick.sub) 0.22 else 0.40, l.rail, l.w);
    }
}

fn title(c: Call, obj: V) []const u8 {
    const s = c.slice(c.get(obj, "name")) orelse return "";
    if (s.len <= 256) return s;
    var end: usize = 256;
    while (end > 0 and s[end] & 0xc0 == 0x80) end -= 1;
    return s[0..end];
}
fn label(c: Call, o: V) ?ct.String {
    const name = c.text(c.get(o, "name")) orelse return null;
    return if (name[0] != 0) name else null;
}
fn preview(dc: Canvas, buf: []u8, w: usize, h: usize, src: ct.Region.ImageView, area: ct.Region, l: Layout, c: Call, view: V, ui: ct.Canvas.Ink) bool {
    const ph: usize = @intFromFloat(@floor(l.top - l.bar));
    const pw = ph * w / h;
    dc.flush();
    for (0..ph) |y| {
        for (0..pw) |x| {
            const u = @as(i32, @intCast(x * w / pw)) - area.x;
            const v = @as(i32, @intCast(y * h / ph)) - area.y;
            if (u < 0 or u >= area.width or v < 0 or v >= area.height) continue;
            const a = src.pixels[@as(usize, @intCast(v)) * src.stride + 4 * @as(usize, @intCast(u)) ..][0..4];
            const b = buf[4 * (y * w + (w - pw) / 2 + x) ..][0..4];
            const bg: u32 = if ((x / 9 + y / 9) & 1 != 0) 48 else 40;
            inline for (0..3) |k| b[k] = @intCast((@as(u32, a[k]) * a[3] + (255 - a[3]) * bg + 127) / 255);
            b[3] = 255;
        }
    }
    const margin = f(w - pw) * 0.5;
    const room = margin - 14 * l.k;
    if (room >= l.size * 5.2 and f(ph) > l.size * 4) {
        const hint = switch (Tool.read(c, view)) {
            .move => "拖动片段",
            .split => "点片段分割",
            .select => "点选片段",
        };
        if (!dc.label(8 * l.k, l.size * 1.4, room, ui.text, hint)) return false;
        if (!dc.label(8 * l.k, l.size * 3, room, ui.muted, "点轨名选轨")) return false;
        if (!dc.label(f(w) - margin + 8 * l.k, l.size * 1.4, room, ui.text, "点标尺定位")) return false;
        if (!dc.label(f(w) - margin + 8 * l.k, l.size * 3, room, ui.muted, "拖标尺平移")) return false;
    }
    return true;
}

const Span = struct {
    left: f64,
    right: f64,
    fn width(s: Span) f64 {
        return s.right - s.left;
    }
};

/// Only advertise points that result in two valid pieces, including with
/// snapping. A short clip may contain no subdivision at all.
fn splitArea(l: Layout, grid: Grid, start: f64, end: f64) Span {
    var a = start + edit.min_length;
    var b = end - edit.min_length;
    if (grid.snap_enabled) {
        const until = l.start + l.visible;
        var first = grid.nearest(@max(a, l.start));
        var last = grid.nearest(@min(b, until));
        if (first - start < edit.min_length or first < l.start) first = grid.nearest(first + grid.step());
        if (end - last < edit.min_length or last >= until) last = grid.nearest(last - grid.step());
        if (first > last) return .{ .left = 0, .right = 0 };
        a = @max(start, first - grid.step() / 2);
        b = @min(end, last + grid.step() / 2);
    }
    return .{ .left = l.axis().map(a), .right = l.axis().map(b) };
}

// Each successive clip covers previous ones. Keep sorted disjoint open
// intervals and publish only the widest still exposed portion of each clip.
fn reportClips(c: Call, targets: Targets, l: Layout, y: f64, track: ct.String, clips: V, view: V, grid: Grid, tool: Tool) bool {
    var free: [1025]Span = undefined;
    free[0] = .{ .left = l.rail, .right = l.w };
    var count: usize = 1;
    const axis = l.axis();
    var i = c.count(clips);
    while (i > 0 and count != 0) {
        i -= 1;
        const clip = c.at(clips, i);
        const start = c.number(clip, "start");
        const end = edit.stop(c, clips, i);
        const left = axis.map(start);
        const right = axis.map(end);
        if (right <= l.rail or left >= l.w) continue;
        const area = if (tool == .split) splitArea(l, grid, start, end) else Span{ .left = left, .right = right };
        var best: Span = .{ .left = 0, .right = 0 };
        var j: usize = 0;
        while (j < count) {
            const gap = free[j];
            if (gap.left >= right) break;
            if (gap.right <= left) {
                j += 1;
                continue;
            }
            const hit: Span = .{ .left = @max(area.left, gap.left), .right = @min(area.right, gap.right) };
            if (hit.width() > best.width()) best = hit;
            if (gap.left < left and gap.right > right) {
                if (count == free.len) return false;
                std.mem.copyBackwards(Span, free[j + 2 .. count + 1], free[j + 1 .. count]);
                free[j].right = left;
                free[j + 1] = .{ .left = right, .right = gap.right };
                count += 1;
                break;
            } else if (gap.left < left) {
                free[j].right = left;
                j += 1;
            } else if (gap.right > right) {
                free[j].left = right;
                break;
            } else {
                std.mem.copyForwards(Span, free[j .. count - 1], free[j + 1 .. count]);
                count -= 1;
            }
        }
        if (best.width() <= 0) continue;
        if (tool == .move and grid.snap_enabled and edit.anchor(c, clip, view) == null) continue;
        var key: [180]u8 = undefined;
        const id = c.text(c.get(clip, "$id")) orelse return false;
        const path = std.fmt.bufPrintSentinel(&key, "/tracks/@{s}/clips/@{s}", .{ track, id }, 0) catch return false;
        if (!targets.add(.{ .key = path.ptr, .action = @tagName(tool), .label = label(c, clip), .unit = "s", .value = c.get(clip, "start"), .rect = .{ .x = best.left, .y = y, .w = best.width(), .h = l.row } })) return false;
    }
    return true;
}

fn paintClips(dc: Canvas, c: Call, clips: V, l: Layout, y: f64, muted: bool, snap_point: V, picked: ?usize) ?ct.String {
    const names = [_][]const u8{ "AV", "V", "IMG", "A", "空" };
    const fills = [_]u32{ 0x23536f, 0x4b4081, 0x714956, 0x18584e, 0x3d4654 };
    const accents = [_]u32{ 0x79cfff, 0xb2a3fb, 0xffa6ae, 0x67e0bd, 0xa5b4c6 };
    const axis = l.axis();
    const k = l.k;
    for (0..c.count(clips)) |j| {
        const p = c.at(clips, j);
        const start = c.number(p, "start");
        const end = edit.stop(c, clips, j);
        const left = @max(l.rail, axis.map(start));
        const right = @min(l.w, axis.map(end));
        const width = right - left;
        if (width <= 0) continue;
        const kind = edit.source(c, @intFromFloat(c.number(p, "source"))) orelse return "无法识别片段来源格式";
        const tone = @backingInt(if (muted) edit.Kind.empty else kind);
        const accent = accents[tone];
        const inset = @min(1, l.row * 0.08);
        const top = y + inset;
        const height = l.row - 3 * inset;
        const box = width - @min(1, width * 0.1);
        dc.rect(left, top, box, height, fills[tone]);
        dc.rect(left, top, box, @min(3 * k, l.row * 0.15), accent);
        if (picked == j) {
            // Keep the stacking order used for picking, including overlapped cuts.
            const border = @min(1.5 * k, box / 2, height / 2);
            dc.rect(left, top, box, border, 0xffffff);
            dc.rect(left, top + height - border, box, border, 0xffffff);
            dc.rect(left, top, border, height, 0xffffff);
            dc.rect(left + box - border, top, border, height, 0xffffff);
        }
        for ([_]bool{ false, true }) |leaving| {
            if (kind == .audio or edit.effect(c, p, leaving) == .none) continue;
            // Clip a long transition to its visible extent without changing
            // its slope. Motion.init uses the full requested length as well.
            const span = c.number(p, if (leaving) "leaveTime" else "enterTime");
            const a = axis.map(if (leaving) start + (c.number(p, "duration") - span) else start);
            const b = axis.map(if (leaving) end else start + span);
            const base = if (leaving) b else a;
            dc.polygon(&.{ .{ .x = if (leaving) a else b, .y = top }, .{ .x = base, .y = top }, .{ .x = base, .y = top + height } }, accent, 0.45, left, right);
        }
        if (snap_point != null) {
            if (edit.anchor(c, p, snap_point)) |offset| {
                const x = axis.map(if (c.matches(snap_point, "snapPoint", "end")) end else start + offset);
                const r = @min(6 * k, height * 0.3);
                dc.polygon(&.{ .{ .x = x - r, .y = top }, .{ .x = x + r, .y = top }, .{ .x = x, .y = top + r } }, 0xffffff, 1, left, right);
            }
        }
        const keys = c.get(p, "keys");
        for (0..c.count(keys)) |q| {
            const x = axis.map(start + c.number(c.at(keys, q), "t"));
            if (x < left or x > right) continue;
            const mid = y + l.row - 6 * k;
            const r = 3 * k;
            dc.polygon(&.{ .{ .x = x - r, .y = mid }, .{ .x = x, .y = mid - r }, .{ .x = x + r, .y = mid }, .{ .x = x, .y = mid + r } }, 0xffca72, 1, 0, l.w);
        }
        if (l.row > l.size + 4 and width > l.size + 9) {
            const name = title(c, p);
            const two_lines = picked == j and l.row >= l.size * 3.8;
            const mid = y + l.row * 0.54 - (if (two_lines) 0.78 * l.size else 0);
            const seconds = c.number(p, "duration");
            const short = seconds < 0.1;
            const length = if (short) seconds * 1000 else seconds;
            var duration_buf: [32]u8 = undefined;
            const duration = std.fmt.bufPrint(&duration_buf, "{d} {s}", .{ @round(length * 1000) / 1000, if (short) "ms" else "s" }) catch return draw_error;
            var buf: [64]u8 = undefined;
            const txt = std.fmt.bufPrint(&buf, "{s} {d}   {d}×   {s}", .{ names[@backingInt(kind)], j + 1, @round(c.number(p, "speed") * 1000) / 1000, duration }) catch return draw_error;
            if (two_lines) {
                var time_buf: [64]u8 = undefined;
                const at = std.fmt.bufPrint(&time_buf, "{d} – {d} s", .{ @round(start * 1e5) / 1e5, @round(end * 1e5) / 1e5 }) catch return draw_error;
                const room = width - 10 * k;
                const info = if (room >= f(at.len) * l.size * 0.6) at else duration;
                if (room >= f(info.len) * l.size * 0.56 and !dc.label(left + 6 * k, mid + 1.45 * l.size, room, accent, info)) return draw_error;
            }
            const spare = width - 10 * k - (if (name.len > 0) 6 * l.size else 0);
            const detail = if (spare >= f(txt.len) * l.size * 0.56) txt else duration;
            const need = f(detail.len) * l.size * 0.56;
            const show = spare >= need and (!two_lines or detail.len == txt.len);
            if (name.len > 0) {
                const reserve = if (show) need + 4 * k else 0;
                if (!dc.label(left + 6 * k, mid, width - 10 * k - reserve, 0xf5f8ff, name)) return draw_error;
                if (show and !dc.label(right - need - 4 * k, mid, need, accent, detail)) return draw_error;
            } else if (!dc.label(left + 6 * k, mid, width - 10 * k, 0xf5f8ff, if (show) detail else names[@backingInt(kind)])) return draw_error;
        }
    }
    return null;
}

fn monitor(c: Call, v: V, view: V) V {
    const hidden = c.text(c.get(view, "hidden")) orelse "";
    if (hidden[0] == 0) return c.preview();
    const Render = *const fn (*ct.CT, V, ct.String) callconv(.c) V;
    const render = c.bind("ct.edit", "ct_edit_monitor") orelse return null;
    return render.invoke(Render, .{ v, hidden });
}

fn suppressed(c: Call, view: V, id: V) bool {
    return c.matches(view, "hidden", c.slice(id) orelse return false);
}

pub fn draw(c: Call, v: V, view: V) V {
    const q = c.request();
    const only = timelineOnly(c);
    const input = if (only) null else monitor(c, v, view) orelse return null;
    if (!only and ct.Signal.parse(c, q) == .audio) return c.get(input, "audio");
    const w: usize = @intFromFloat(c.number(q, "width"));
    const h: usize = @intFromFloat(c.number(q, "height"));
    const t = c.number(q, "t");
    const tracks = c.get(v, "tracks");
    const rows = c.count(tracks);
    const l = Layout.init(c, v, view, f(w), f(h));
    const k = l.k;
    const out = c.buffer(w * h * 4) orelse return c.fail("无法生成时间线图像");
    const dc = Canvas.init(out.bytes, w, h, l.size) orelse return c.fail("时间线画布创建失败，请检查系统文字绘制组件");
    defer dc.deinit();
    const ui = ct.abi.ct_ink(c.raw);
    dc.rect(0, 0, l.w, l.h, ui.background);
    if (!only) {
        const area = ct.Region.parse(c, q) orelse return c.fail("预览帧尺寸错误");
        const src = ct.Region.view(c, q, c.get(input, "image")) orelse return c.fail("预览帧尺寸错误");
        if (!preview(dc, out.bytes, w, h, src, area, l, c, view, ui)) return c.fail(draw_error);
    }
    const grid = Grid.fromView(c, view);
    const tool = Tool.read(c, view);
    const chosen = c.index(tracks, c.get(view, "track"));
    if (rows == 0 and !dc.label(10, l.top + (l.h - l.top) * 0.5, l.w - 20, ui.muted, "在轨道属性中添加轨道和片段")) return c.fail(draw_error);
    // This backend already works in physical observation pixels.
    const targets: Targets = .{ .call = c, .rows = c.array() orelse return null, .image = out.value, .scale = 1, .width = l.w, .height = l.h };
    for (0..rows) |i| {
        const track = c.at(tracks, i);
        const clips = c.get(track, "clips");
        const hidden = !only and suppressed(c, view, c.get(track, "$id"));
        const picked = if (!hidden and chosen == i) c.index(clips, c.get(view, "clip")) else null;
        const muted = c.number(track, "muted") != 0;
        const y = l.top + l.row * f(i);
        dc.rect(0, y, l.w, l.row - 1, if (i % 2 != 0) ui.stripe else ui.lane);
        dc.rect(0, y, l.rail - 1, l.row - 1, ui.control);
        if (chosen == i) dc.rect(0, y, 3 * k, l.row - 1, ui.selected);
        if (l.row > l.size) {
            var buf: [288]u8 = undefined;
            const color = if (chosen == i) ui.selected else if (muted) ui.muted else ui.text;
            const room = l.rail - 10 * k;
            const txt = std.fmt.bufPrint(&buf, "{d}  {s}{s}", .{ i + 1, if (muted) @as([]const u8, "停用 ") else "", title(c, track) }) catch return c.fail(draw_error);
            const detail = picked != null and l.row >= 2.9 * l.size and room >= 4.8 * l.size;
            const mid = y + l.row * 0.5;
            if (!dc.label(7 * k, mid - (if (detail) 0.72 * l.size else 0), room, color, txt)) return c.fail(draw_error);
            if (detail) {
                const which = std.fmt.bufPrint(&buf, "片段 {d}", .{picked.? + 1}) catch return c.fail(draw_error);
                if (!dc.label(7 * k, mid + 0.72 * l.size, room, color, which)) return c.fail(draw_error);
            }
        }
        const id = c.text(c.get(track, "$id")) orelse return c.fail("轨道缺少编号");
        var key: [96]u8 = undefined;
        const path = std.fmt.bufPrintSentinel(&key, "/tracks/@{s}", .{id}, 0) catch return c.fail("轨道编号过长");
        if (!targets.add(.{ .key = path.ptr, .action = "select", .value = c.get(track, "$id"), .label = label(c, track), .rect = .{ .x = 0, .y = y, .w = l.rail, .h = l.row } })) return null;
        if (hidden) {
            if (l.row > l.size and !dc.label(l.rail + 8 * k, y + l.row * 0.5, l.w - l.rail - 12 * k, ui.accent, "仅本视图已屏蔽")) return c.fail(draw_error);
            continue;
        }
        if (paintClips(dc, c, clips, l, y, muted, if (grid.snap_enabled and tool == .move) view else null, picked)) |err| return c.fail(err);
        if (!reportClips(c, targets, l, y, id, clips, view, grid, tool)) return c.fail("无法登记片段位置");
    }
    if (!ruler(dc, l, t, ui, grid)) return c.fail(draw_error);
    if (rows != 0) guides(dc, l, ui, grid);
    if (t >= l.start and t < l.start + l.visible) {
        const marker = l.axis().map(t);
        dc.rect(marker - k, l.top - l.bar, 2 * k, if (rows != 0) l.h - l.top + l.bar else l.bar, ui.selected);
        dc.rect(marker - 4 * k, l.top - l.bar, 8 * k, 5 * k, ui.selected);
    }
    const output = if (only) out.value else ct.Signal.value(c, out.value, c.get(input, "audio")) orelse return c.fail("无法交付音画预览");
    const reply = targets.withOutput(output) orelse return null;
    c.put(reply, "plot", l.plot(c) orelse return null);
    return reply;
}

fn select(c: Call, reply: V, view: V, track: V, clip: V) V {
    const next = c.clone(view) orelse return null;
    c.put(next, "track", track);
    if (clip != null) {
        c.put(next, "clip", clip);
    } else if (!c.putText(next, "clip", "")) return null;
    c.put(reply, "view", next);
    return reply;
}

pub fn interact(c: Call, v: V, view: V, event: V, stroke: V) V {
    const reply = c.object() orelse return c.fail("无法创建剪辑手势回复");
    const x = c.number(event, "x");
    const y = c.number(event, "y");
    if (c.matches(event, "phase", "down")) {
        const l = Layout.init(c, v, view, c.number(event, "width"), c.number(event, "height"));
        if (y < l.top - l.bar) return reply;
        const tracks = c.get(v, "tracks");
        const gesture = c.object() orelse return c.fail("无法记录按下位置");
        if (y < l.top) {
            if (x < l.rail) return reply;
            if (!c.putNumber(gesture, "origin", l.start) or !c.putNumber(gesture, "seekTo", l.axis().unmap(x))) return null;
        } else {
            const track = c.at(tracks, @intFromFloat((y - l.top) / l.row)) orelse return reply;
            const id = c.get(track, "$id");
            if (x < l.rail) return select(c, reply, view, id, null);
            if (!timelineOnly(c) and suppressed(c, view, id)) return reply;
            const axis = l.axis();
            const clips = c.get(track, "clips");
            var i = c.count(clips);
            const p = while (i > 0) {
                i -= 1;
                const item = c.at(clips, i);
                const first = c.number(item, "start");
                if (x >= axis.map(first) and x < axis.map(edit.stop(c, clips, i))) break item;
            } else return reply;
            const clip = c.get(p, "$id");
            const start = c.number(p, "start");
            const grid = Grid.fromView(c, view);
            const tool = Tool.read(c, view);
            if (tool == .split) {
                const t = grid.snap(axis.unmap(x));
                if (t < l.start or t >= l.start + l.visible) return reply;
                if (t - start < edit.min_length or edit.stop(c, clips, i) - t < edit.min_length) return reply;
                c.put(reply, "values", edit.apply(c, v, id, clip, t, .split) orelse return null);
            }
            c.put(gesture, "track", id);
            c.put(gesture, "clip", clip);
            c.put(reply, "gesture", gesture);
            // Local clip keys can repeat on other tracks. Drop the old child
            // before binding the exact hit on the next step of this gesture.
            const switching = !c.matches(view, "track", c.slice(id) orelse return null);
            _ = select(c, reply, view, id, if (switching) null else clip) orelse return null;
            if (tool != .move) return reply;
            if (!c.putNumber(gesture, "origin", start) or !c.putNumber(gesture, "limit", edit.moveLimit(c, v, p))) return null;
            if (grid.snap_enabled) {
                const offset = edit.anchor(c, p, view) orelse return c.fail(edit.no_anchor);
                if (!c.putNumber(gesture, "offset", offset)) return null;
                c.put(gesture, "grid", view);
            }
        }
        c.put(gesture, "x", c.get(event, "x"));
        if (!c.putNumber(gesture, "scale", l.seconds_per_pixel)) return null;
        c.put(reply, "gesture", gesture);
        return reply;
    }
    if (c.get(stroke, "track")) |track| {
        const clip = c.get(stroke, "clip");
        if (!c.matches(view, "clip", c.slice(clip) orelse return null)) _ = select(c, reply, view, track, clip) orelse return null;
    }
    if (c.get(stroke, "origin") == null) return reply;
    const dx = (x - c.number(stroke, "x")) * c.number(stroke, "scale");
    const origin = c.number(stroke, "origin");
    if (c.get(stroke, "track")) |track| {
        const limit = c.number(stroke, "limit");
        var start = origin + dx;
        if (c.get(stroke, "grid")) |saved| {
            // Keep a click or a drag returning to the press at its exact
            // original position, including when the previous draft moved.
            const offset = c.number(stroke, "offset");
            const grid = Grid.fromView(c, saved);
            start = if (@abs(x - c.number(stroke, "x")) < c.scale()) origin else grid.nearest(start + offset) - offset;
        }
        const next = edit.apply(c, v, track, c.get(stroke, "clip"), @min(limit, @max(0, start)), .move) orelse return null;
        c.put(reply, "values", next);
    } else {
        const click = @abs(x - c.number(stroke, "x")) < 2 * c.scale();
        const range = ct.Canvas.TimeRange.read(c, c.get(view, "range"));
        const first = if (click) origin else std.math.clamp(origin - dx, -1e9, 1e9);
        if (click) _ = ct.Canvas.TimeRange.endSeek(c, reply, event, stroke) orelse return null;
        if (first == range.first) return reply;
        const next = c.clone(view) orelse return c.fail("无法平移时间尺");
        const moved = ct.Canvas.TimeRange{ .first = first, .span = range.span };
        c.put(next, "range", moved.value(c) orelse return null);
        c.put(reply, "view", next);
    }
    return reply;
}
