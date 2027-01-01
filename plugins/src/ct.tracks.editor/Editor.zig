//! Drawing and pointer capture use the same time-to-screen mapping.
const std = @import("std");
const ct = @import("cutrans");
const raster = @import("graphics");
const V = ct.Value;
const fmt = raster.format;
const header = 64;
const row_height = 56;

fn fp(x: anytype) f64 {
    return @floatFromInt(x);
}

const Timeline = struct {
    width: f64,
    height: f64,
    zoom: f64,
    left: f64,
    origin: f64,
    seconds_per_pixel: f64,
    first: usize,

    fn init(c: ct.Call, view: V, count: usize) Timeline {
        const zoom = @max(1, 0.85 * c.scale());
        const q = c.request();
        const width = @ceil(c.number(q, "width") / zoom);
        const left = @min(208, @floor(width * 0.30));
        const range = ct.Canvas.TimeRange.read(c, c.get(view, "range"));
        return .{ .width = width, .height = @ceil(c.number(q, "height") / zoom), .left = left, .zoom = zoom, .origin = range.first, .seconds_per_pixel = range.span / @max(1, width - left), .first = @intFromFloat(@min(c.number(view, "first") - 1, fp(count -| 1))) };
    }
};

const Canvas = struct {
    surface: raster.Surface,
    normal: raster.Font,
    small: raster.Font,
    t: Timeline,
    ink: ct.abi.CTInk,

    fn rect(p: Canvas, x: f64, y: f64, w: f64, h: f64, color: u32) void {
        p.surface.box(x, y, w, h, 0, color);
    }
    fn label(p: Canvas, x: f64, y: f64, w: f64, color: u32, small: bool, text: ct.String) void {
        p.surface.baseline(if (small) p.small else p.normal, x, y, w, p.t.height, color, std.mem.span(text));
    }
    fn meter(p: Canvas, audio: ct.audio.PCM) void {
        const width = @min(168, p.t.width * 0.24);
        var peak = [_]f64{ 0, 0 };
        for (0..audio.window.frames) |i| {
            for (0..2) |ch| peak[ch] = @max(peak[ch], @abs(audio.samples.?[2 * i + ch]));
        }
        for (peak, 0..) |v, ch| {
            const x = p.t.width - width - 46;
            const y = 10 + fp(ch) * 9;
            p.rect(x, y, width, 5, p.ink.control);
            const amount = std.math.clamp(1 + @log10(@max(v, 0.001)) / 3, 0, 1);
            p.rect(x, y, width * amount, 5, if (v > 1) p.ink.@"error" else p.ink.accent);
        }
    }
};

pub fn image(c: ct.Call, rows: V, view: V, audio: ct.audio.PCM) V {
    const q = c.request();
    const width: usize = @intFromFloat(c.number(q, "width"));
    const height: usize = @intFromFloat(c.number(q, "height"));
    if (width == 0 or height == 0 or height > std.math.maxInt(isize) / 4 / width) return null;
    const pixels = c.buffer(4 * width * height) orelse return null;
    const t = Timeline.init(c, view, c.count(rows));
    const surface = raster.Surface.open(pixels.bytes, width, height) orelse return null;
    defer surface.close();
    surface.transform(0, 0, t.zoom);
    const left = t.left;
    const right = t.width - left;
    const scale = std.math.clamp(left / 152, 1, 1.4);
    const normal = raster.Font.system(14 * scale) orelse return null;
    defer normal.release();
    const small = raster.Font.system(11 * scale) orelse return null;
    defer small.release();
    const ui = ct.abi.ct_ink(c.raw);
    const p = Canvas{ .surface = surface, .normal = normal, .small = small, .t = t, .ink = ui };
    const now = c.number(q, "t");
    const ruler = ct.abi.ct_time_axis(.{ .first = t.origin, .span = right * t.seconds_per_pixel }, .{ .x = left, .y = 0, .w = right, .h = t.height });
    const selected = ct.abi.ct_index(c.raw, rows, c.get(view, "track"));
    const solo = c.number(view, "solo") != 0;
    var text: [128]u8 = undefined;
    p.rect(0, 0, t.width, t.height, ui.background);
    p.rect(0, 0, t.width, 34, ui.lane);
    p.label(12, 22, left - 15, ui.accent, false, if (solo) (if (selected < 0) "请点选独听轨" else "当前轨独听") else "混合试听");
    p.label(left + 8, 22, right * 0.47, ui.selected, false, fmt(&text, "%.6f s", .{now}));
    p.meter(audio);
    p.label(12, 54, left - 20, ui.muted, true, fmt(&text, "共 %zu 轨", .{c.count(rows)}));
    const digits: i32 = @intFromFloat(std.math.clamp(@ceil(-@log10(t.seconds_per_pixel * 10)), 1, 6));
    const half_unit = 0.5 * std.math.pow(f64, 10, -fp(digits));
    for (0..5) |tick| {
        const offset = right * fp(tick) / 5;
        const x = left + @floor(offset);
        p.rect(x, 59, 1, t.height - 59, ui.control);
        const time = ct.abi.ct_unmap(ruler, left + offset);
        p.label(x + 4, 54, right / 5 - 6, ui.muted, true, fmt(&text, "%.*f", .{ digits, if (@abs(time) < half_unit) @as(f64, 0) else time }));
    }
    if (c.count(rows) == 0) {
        p.label(14, 99, t.width - 28, ui.text, false, "在「音轨」中新增一行，选择音源并应用。");
        return pixels.value;
    }
    for (t.first..c.count(rows)) |i| {
        const y = header + fp(i - t.first) * row_height;
        if (y >= t.height) break;
        const row = c.at(rows, i);
        const active = selected == i;
        const mute = c.number(row, "mute") != 0;
        const accent = if (mute or (solo and !active)) ui.disabled else if (active) ui.accent else ui.info;
        p.rect(0, y, left, row_height - 1, if (active) ui.control else ui.lane);
        p.rect(0, y, 3, row_height - 1, accent);
        p.rect(left, y + row_height - 1, right, 1, ui.line);
        p.label(12, y + 22, 26, accent, true, fmt(&text, "%02zu", .{i + 1}));
        p.label(41, y + 22, left - 48, ui.text, false, c.text(c.get(row, "name")) orelse "");
        const start = c.number(row, "start");
        p.label(12, y + 42, left - 17, ui.muted, true, if (mute) fmt(&text, "输出静音   ·   %.6f s", .{start}) else fmt(&text, "%+.1f dB   ·   %.6f s", .{ c.number(row, "db"), start }));
        const marker = @floor(ct.abi.ct_map(ruler, start));
        const from = @max(left, marker);
        if (from < t.width) {
            p.rect(from, y + 12, t.width - from, 31, if (active) ui.control else ui.stripe);
            p.rect(from, y + 26, t.width - from, 2, accent);
            if (marker >= left) p.rect(marker, y + 8, 3, 39, accent) else p.label(left + 5, y + 23, 25, accent, true, "←");
        } else p.label(t.width - 24, y + 31, 22, accent, false, "→");
    }
    if (now >= ruler.a and now < ruler.b) p.rect(@floor(ct.abi.ct_map(ruler, now)), 57, 1, t.height - 57, ui.selected);
    if (fp(c.count(rows) - t.first) * row_height + header + 36 <= t.height) {
        p.rect(0, t.height - 30, t.width, 30, ui.stripe);
        p.label(12, t.height - 10, t.width - 24, ui.muted, true, "点轨名选择  ·  横拖时间条调整起点  ·  数值框可输入精确秒数");
    }
    return pixels.value;
}

pub fn interact(c: ct.Call, values: V, view: V, event: V, gesture: V) V {
    const result = c.object() orelse return c.fail("无法创建编辑结果");
    const rows = c.get(values, "tracks");
    const x = c.number(event, "x");
    if (c.matches(event, "phase", "down")) {
        const t = Timeline.init(c, view, c.count(rows));
        const y = c.number(event, "y") / t.zoom;
        if (y >= 34 and y < header and x / t.zoom >= t.left)
            return ct.Canvas.TimeRange.beginSeek(c, result, t.origin + (x / t.zoom - t.left) * t.seconds_per_pixel);
        if (y < header) return result;
        const row = c.at(rows, t.first + @as(usize, @intFromFloat((y - header) / row_height))) orelse return result;
        const key = c.get(row, "$id");
        const next = c.clone(view) orelse return c.fail("无法更新选轨");
        c.put(next, "track", key);
        c.put(result, "view", next);
        if (x / t.zoom >= t.left) {
            const g = c.object() orelse return c.fail("无法记录拖动起点");
            c.put(g, "track", key);
            c.put(g, "x", c.get(event, "x"));
            if (!c.putNumber(g, "scale", t.seconds_per_pixel / t.zoom)) return null;
            c.put(g, "start", c.get(row, "start"));
            c.put(result, "gesture", g);
        }
        return result;
    }
    const id = c.text(c.get(gesture, "track")) orelse return ct.Canvas.TimeRange.endSeek(c, result, event, gesture);
    const row = c.byKey(rows, id) orelse return result;
    const dx = x - c.number(gesture, "x");
    var start = c.number(gesture, "start");
    if (dx != 0) {
        const rate = c.number(c.request(), "rate");
        start = @round((start + dx * c.number(gesture, "scale")) * rate) / rate;
    }
    if (start == c.number(row, "start")) return result;
    const next = c.clone(values) orelse return c.fail("无法修改音轨起点");
    const tracks = c.clone(rows) orelse return c.fail("无法修改音轨起点");
    const changed = c.clone(row) orelse return c.fail("无法修改音轨起点");
    if (!c.putNumber(changed, "start", start)) return c.fail("无法修改音轨起点");
    c.setByKey(tracks, id, changed);
    c.put(next, "tracks", tracks);
    c.put(result, "values", next);
    return result;
}
