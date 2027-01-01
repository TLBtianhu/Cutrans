//! Shared 640 × 360 mixer artwork. Geometry, drawing and pointer capture all
//! use the same transform from logical controls to the raw observation.
const std = @import("std");
const ct = @import("cutrans");
const raster = @import("platform/Apple.zig");
const Monitor = @import("Monitor.zig");
const V = ct.Value;
const S = ct.String;
pub const fmt = raster.format;
pub fn fp(n: anytype) f64 {
    return @floatFromInt(n);
}

const Geometry = struct {
    x: f64,
    y: f64,
    k: f64,

    fn fit(w: f64, h: f64) Geometry {
        const k = @min(w / 640, h / 360);
        return .{ .x = w * 0.5 - 320 * k, .y = h * 0.5 - 180 * k, .k = k };
    }
};

pub const Canvas = struct {
    surface: raster.Surface,
    font: raster.Font,
    numbers: raster.Font,
    ink: ct.Canvas.Ink,
    audio: V,
    image: V,
    pcm: ct.audio.PCM,
    targets: ?ct.Canvas.Targets,
    fit: Geometry,

    pub fn open(c: ct.Call, audio: V, ink: ct.Canvas.Ink, controls: bool, want_targets: bool) ?Canvas {
        const q = c.request();
        const window = ct.audio.window(c, q) orelse return null;
        const pcm = ct.audio.read(c, audio, window) orelse return null;
        const w = c.number(q, "width");
        const h = c.number(q, "height");
        const width: usize = @intFromFloat(w);
        const height: usize = @intFromFloat(h);
        if (width == 0 or height == 0 or height > std.math.maxInt(isize) / 4 / width) return null;
        const pixels = c.buffer(width * height * 4) orelse return null;
        const fit = Geometry.fit(w, h);
        const targets: ?ct.Canvas.Targets = if (want_targets) .{ .call = c, .rows = c.array() orelse return null, .image = pixels.value, .scale = 1, .width = w, .height = h } else null;
        const font = raster.Font.named("PingFangSC-Medium", 16) orelse return null;
        const numbers = raster.Font.named("Menlo-Bold", 16) orelse {
            font.release();
            return null;
        };
        var surface = raster.Surface.open(pixels.bytes, width, height) orelse {
            font.release();
            numbers.release();
            return null;
        };
        surface.box(0, 0, w, h, 0, ink.background);
        surface.transform(fit.x, fit.y, fit.k);
        if (controls) surface.setGradient(&.{ 1, 1, 1, 0.40, 1, 1, 1, 0.14, 1, 1, 1, 0, 0, 0.03, 0.08, 0.14, 0, 0.03, 0.08, 0.30 }, &.{ 0, 0.08, 0.48, 0.9, 1 });
        return .{ .surface = surface, .font = font, .numbers = numbers, .ink = ink, .image = pixels.value, .audio = audio, .pcm = pcm, .fit = fit, .targets = targets };
    }
    pub fn close(p: Canvas) void {
        p.font.release();
        p.numbers.release();
        p.surface.close();
    }
    pub fn result(p: Canvas, c: ct.Call) V {
        const av = c.object() orelse return c.fail("无法分配混音台音画");
        c.put(av, "audio", p.audio);
        c.put(av, "image", p.image);
        return if (p.targets) |targets| targets.withOutput(av) else av;
    }
    pub fn box(p: Canvas, x: f64, y: f64, w: f64, h: f64, r: f64, color: u32) void {
        p.surface.box(x, y, w, h, r, color);
    }
    pub fn circle(p: Canvas, x: f64, y: f64, r: f64, fill: bool, color: u32) void {
        p.surface.circle(x, y, r, fill, color);
    }
    pub fn label(p: Canvas, x: f64, y: f64, w: f64, size: f64, color: u32, text: S) void {
        // Bound shaping costs for an arbitrary UTF-8 track name.
        var len: usize = 0;
        while (len < 256 and text[len] != 0) len += 1;
        while (len != 0 and text[len] & 0xc0 == 0x80) len -= 1;
        const numeric = for (text[0..len]) |ch| {
            if (std.mem.findScalar(u8, "+-0123456789. /", ch) == null) break false;
        } else true;
        p.surface.centered(if (numeric) p.numbers else p.font, x, y, w, size / 16, color, text[0..len]);
    }
    pub fn pad(p: Canvas, x: f64, y: f64, w: f64, h: f64, r: f64, color: u32) void {
        p.box(x, y + 1, w, h, r, p.ink.background);
        p.box(x, y, w, h, r, color);
        p.surface.shade(x, y, w, h, r);
    }
    pub fn button(p: Canvas, x: f64, y: f64, w: f64, title: S, on: bool, color: u32) void {
        p.pad(x - w / 2, y - 11, w, 22, 4, if (on) color else p.ink.control);
        p.label(x, y, w - 4, 12, if (on) p.ink.onAccent else p.ink.text, title);
    }
    pub fn pager(p: Canvas, lo: f64, hi: f64, title: S, count: usize, first: usize) void {
        var s: [64]u8 = undefined;
        p.label((lo + hi) / 2, 23, hi - lo - 22, 11, p.ink.muted, fmt(&s, "%s %zu / %zu", .{ title, first / 8 + 1, @max((count + 7) / 8, 1) }));
        p.label(lo, 22, 18, 20, if (first > 0) p.ink.text else p.ink.disabled, "‹");
        p.label(hi, 22, 18, 20, if (first + 8 < count) p.ink.text else p.ink.disabled, "›");
    }
    fn toggleTarget(p: Canvas, rect: ct.Canvas.Rect, key: S, action: S, label_text: S, on: bool) bool {
        const k = p.fit.k;
        return p.targets.?.add(.{
            .key = key,
            .action = action,
            .label = label_text,
            .value = p.targets.?.call.boolean(on) orelse return false,
            .rect = .{ .x = p.fit.x + rect.x * k, .y = p.fit.y + rect.y * k, .w = rect.w * k, .h = rect.h * k },
        });
    }
    pub fn top(p: Canvas, l: Layout, title: S) bool {
        var s: [80]u8 = undefined;
        p.box(17, 11, 3, 24, 1, p.ink.accent);
        p.label(66, 23, 82, 16, p.ink.text, title);
        if (l.monitor.mask.len > 0) {
            p.button(155, 23, 80, "复位 M/S", true, p.ink.selected);
            if (!p.toggleTarget(reset, "/monitor", "monitor-reset", "清除本视图全部监听开关", true)) return false;
        } else p.label(155, 23, 80, 11, p.ink.muted, "M/S 仅监听");
        p.pager(351, 462, if (l.group) "编组" else "输入", l.count, l.first);
        p.label(555, 23, 143, 11, p.ink.muted, fmt(&s, "%u 路   ·   %.3g kHz   ·   前瞻 %u 帧", .{ p.pcm.channels, fp(p.pcm.window.rate) / 1000, p.pcm.latency }));
        return true;
    }
    pub fn titleAt(p: Canvas, c: ct.Call, row: V, index: usize, x: f64, y: f64, w: f64, color: u32) void {
        const name = c.text(c.get(row, "name")) orelse @as(S, "");
        var buf: [24]u8 = undefined;
        const code = fmt(&buf, "%02zu", .{index + 1});
        const span = @min(w * 0.42, 16 + 6 * fp(std.mem.len(code) -| 2));
        if (name[0] == 0) return p.label(x, y, w, 13, color, code);
        p.label(x - (w - span) / 2, y, span, 10, p.ink.muted, code);
        p.label(x + (span + 3) / 2, y, w - span - 3, 12, color, name);
    }
    pub fn peakColor(p: Canvas, peak: f64) u32 {
        return if (peak >= 1) p.ink.@"error" else if (peak >= 0.5) p.ink.selected else p.ink.accent;
    }
    pub fn peakLabel(p: Canvas, x: f64, y: f64, w: f64, peak: f64) void {
        var s: [40]u8 = undefined;
        p.label(x, y, w, 10, if (peak > 0) p.peakColor(peak) else p.ink.muted, if (peak > 0) fmt(&s, "%.1f", .{20 * @log10(peak)}) else "−∞");
    }
    pub fn peakBar(p: Canvas, x: f64, y: f64, w: f64, peak: f64) void {
        p.box(x, y - 3, w, 6, 1, p.ink.control);
        const ratio = peakRatio(peak);
        p.box(x, y - 3, w * @min(0.9, ratio), 6, 0, p.ink.accent);
        if (ratio > 0.9) p.box(x + 0.9 * w, y - 3, w * (ratio - 0.9), 6, 0, if (peak >= 1) p.ink.@"error" else p.ink.selected);
    }
};

pub fn peakRatio(peak: f64) f64 {
    return if (peak > 0) std.math.clamp(1 + @log10(peak) / 3, 0, 1) else 0;
}
pub fn page(n: usize, count: usize) usize {
    return 8 * @min(n -| 1, (count -| 1) / 8);
}

const reset = ct.Canvas.Rect{ .x = 115, .y = 12, .w = 80, .h = 22 };
const Switch = enum { mute, solo, groups };

/// The same logical button rectangles drive drawing, target delivery and hits.
pub const Switches = struct {
    x: f64,
    y: f64,
    group: bool = false,
    fader: bool = false,

    fn rect(b: Switches, solo: bool) ct.Canvas.Rect {
        const dx: f64 = if (b.group) 0 else if (b.fader) 13.5 else 13;
        const w: f64 = if (b.group) 51 else if (b.fader) 24 else 22;
        return .{ .x = b.x + (if (solo) dx else -dx) - w / 2, .y = b.y - 11, .w = w, .h = 22 };
    }

    pub fn hit(b: Switches, p: Pointer) ?Switch {
        if (p.inside(b.rect(false))) return if (b.group) .groups else .mute;
        if (!b.group and p.inside(b.rect(true))) return .solo;
        return null;
    }

    pub fn show(b: Switches, c: ct.Call, p: Canvas, l: Layout, row: V) bool {
        const id = c.text(c.get(row, "$id")) orelse return false;
        var path: [96]u8 = undefined;
        const key = fmt(&path, if (b.group) "/groups/@%s" else "/tracks/@%s", .{id});
        for ([_]bool{ false, true }) |solo| {
            if (solo and b.group) break;
            const r = b.rect(solo);
            const keys = if (b.group) l.monitor.groups else if (solo) l.monitor.solo else l.monitor.mute;
            const on = keys.contains(std.mem.span(id));
            p.button(r.x + r.w / 2, b.y, r.w, if (solo) "S" else "M", on, if (solo) p.ink.selected else p.ink.@"error");
            if (!p.toggleTarget(r, key, if (solo) "monitor-solo" else "monitor-mute", if (solo) "本视图独听" else "本视图静音", on)) return false;
        }
        return true;
    }
};

pub fn draw(c: ct.Call, v: V, view: V, comptime group_page: bool, comptime paint: fn (ct.Call, Canvas, Layout) bool) V {
    const Measure = *const fn (*ct.CT, V, i32, ?[*]f64, usize, ?[*]const u8, usize) callconv(.c) V;
    const measure = c.bind("ct.mixer", "ct_mixer_monitor") orelse return null;
    var arena = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    defer arena.deinit();
    const allocator = arena.allocator();
    const m = Monitor.init(c, allocator, v, c.get(view, "monitor")) catch return c.fail("无法按轨道和编组键建立监听");
    const mask = if (m.mask.len > 0) m.mask.ptr else null;
    if (c.matches(c.request(), "signal", "audio")) return measure.invoke(Measure, .{ v, 0, null, 0, mask, m.mask.len });
    var l = Layout.init(c, v, view, group_page and c.matches(view, "strips", "编组"), true);
    l.monitor = m;
    l.peaks = allocator.alloc(f64, l.count + 1) catch return c.fail("无法分配混音台表头");
    const audio = measure.invoke(Measure, .{ v, @intFromBool(l.group), l.peaks.ptr, l.count, mask, m.mask.len }) orelse return null;
    const canvas = Canvas.open(c, audio, ct.abi.ct_ink(c.raw), true, true) orelse return c.fail("无法创建混音台画布，请检查取样窗口和音频");
    defer canvas.close();
    if (!paint(c, canvas, l)) return c.fail("无法生成混音台控件");
    return canvas.result(c);
}

pub const Layout = struct {
    v: V,
    view: V,
    rows: V,
    group: bool,
    count: usize = 0,
    first: usize = 0,
    n: usize = 0,
    focus: isize = -1,
    peaks: []f64 = &.{},
    monitor: Monitor = .{},

    pub fn init(c: ct.Call, v: V, view: V, group: bool, full: bool) Layout {
        var l = Layout{ .v = v, .view = view, .group = group, .rows = c.get(v, if (group) "groups" else "tracks") };
        // A drag reads the captured row by key. Only the initial hit needs
        // the current visible order, page and focus.
        if (full) {
            l.count = c.count(l.rows);
            l.first = page(@intFromFloat(c.number(view, if (group) "groups" else "bank")), l.count);
            l.n = @min(8, l.count - l.first);
            if (!group) l.focus = ct.abi.ct_index(c.raw, l.rows, c.get(view, "focus"));
        }
        return l;
    }

    pub fn focusAt(l: Layout, c: ct.Call, p: Pointer, index: usize) V {
        const key = if (index == l.focus) c.str("") else c.get(c.at(l.rows, index), "$id");
        return p.setting(c, l.view, "focus", key);
    }

    pub fn change(l: Layout, c: ct.Call, p: Pointer, input: V) V {
        const row = c.clone(input) orelse return c.fail("无法写入混音轨");
        const copy = c.clone(l.v) orelse return c.fail("无法写入混音轨");
        const rows = c.clone(l.rows) orelse return c.fail("无法写入混音轨");
        c.setByKey(rows, c.text(c.get(input, "$id")) orelse return c.fail("缺少混音轨键"), row);
        c.put(copy, if (l.group) "groups" else "tracks", rows);
        c.put(p.reply, "values", copy);
        return row;
    }
    pub fn toggle(l: Layout, c: ct.Call, p: Pointer, index: usize, field: Switch) V {
        const next = Monitor.toggle(c, c.get(l.view, "monitor"), l.rows, index, @tagName(field)) orelse return null;
        return p.setting(c, l.view, "monitor", next);
    }
};

pub const Pointer = struct {
    x: f64,
    y: f64,
    t: f64,
    down: bool,
    reply: V,
    gesture: V,

    pub fn init(c: ct.Call, event: V, gesture: V) ?Pointer {
        const g = Geometry.fit(c.number(event, "width"), c.number(event, "height"));
        if (g.k <= 0) return null;
        const down = c.matches(event, "phase", "down");
        return .{ .x = (c.number(event, "x") - g.x) / g.k, .y = (c.number(event, "y") - g.y) / g.k, .t = c.number(event, "t"), .down = down, .reply = c.object() orelse return null, .gesture = (if (down) c.object() else gesture) orelse return null };
    }

    pub fn setting(p: Pointer, c: ct.Call, view: V, field: S, value: V) V {
        const copy = c.clone(view) orelse return c.fail("无法更新混音台视图");
        c.put(copy, field, value orelse return c.fail("无法更新混音台视图"));
        c.put(p.reply, "view", copy);
        return p.reply;
    }

    fn inside(p: Pointer, r: ct.Canvas.Rect) bool {
        return p.x >= r.x and p.x < r.x + r.w and p.y >= r.y and p.y < r.y + r.h;
    }

    pub fn pageClick(p: Pointer, c: ct.Call, l: Layout) V {
        if (p.inside(reset) and Monitor.canReset(c, l.v, c.get(l.view, "monitor")))
            return p.setting(c, l.view, "monitor", c.object());
        if (@abs(p.x - 351) <= 12 or @abs(p.x - 462) <= 12) {
            const first = page(l.first / 8 + @as(usize, if (p.x < 407) 0 else 2), l.count);
            return p.setting(c, l.view, if (l.group) "groups" else "bank", c.num(fp(first / 8 + 1)));
        }
        return p.reply;
    }
};
