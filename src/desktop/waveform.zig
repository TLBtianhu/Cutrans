//! A disposable summary of this window's visible audio. Cache extrema and
//! energy, never plugin buffers. At most one quarter-second read per UI frame.
const std = @import("std");
const ui = @import("nanoui").ui;
const theme = @import("inspector").theme;
const ctl = @import("controls.zig");
const host = @import("session");
const j = host.j;
const audio = host.playback;
const Lane = @import("observation.zig").Lane;
pub const Ruler = @import("workspace/ruler.zig").Ruler;
const Axis = @import("workspace/ruler.zig").Axis;
const Arena = std.heap.ArenaAllocator;
const backing = std.heap.page_allocator;
const per_second = 4;
const frames = audio.rate / per_second;

const Bin = struct {
    low: f32 = 0,
    high: f32 = 0,
    rms: f32 = 0,
};

const Segment = struct {
    number: ?i64 = null,
    lanes: [2][]Bin = undefined,

    fn summarize(self: *Segment, number: i64, sound: host.media.Audio) void {
        const pcm = std.mem.bytesAsSlice(u32, sound.pcm);
        const stride = @divExact(frames, self.lanes[0].len);
        self.number = number;
        for (0..sound.channels) |ch| {
            for (self.lanes[ch], 0..) |*bin, k| {
                var energy: f64 = 0;
                bin.* = .{};
                for (0..stride) |i| {
                    const bits = pcm[(k * stride + i) * sound.channels + ch];
                    const sample: f32 = @bitCast(std.mem.littleToNative(u32, bits));
                    bin.high = @max(bin.high, sample);
                    bin.low = @min(bin.low, sample);
                    energy += @as(f64, sample) * sample;
                }
                bin.rms = @floatCast(@sqrt(energy / @as(f64, @floatFromInt(stride))));
            }
        }
    }
};

// Use all samples through an hour. Beyond that, request at most one real
// quarter-second per column. Empty gaps in this overview are unknown.
const Window = struct {
    // Indices into a regular grid of requests. A change of sampling step
    // invalidates the correspondence between an index and its audio.
    start: i64,
    end: i64,
    current: i64,
    first_bin: i64,
    last_bin: i64,
    bins: i64,
    step: i64,

    fn init(plot: Axis, t: f64) Window {
        const lo: i64 = @intFromFloat(@floor(plot.first * per_second));
        const hi: i64 = @intFromFloat(@ceil((plot.first + plot.span) * per_second));
        // Deliberately leave visible gaps between sparse measurements.
        const limit: i64 = @intFromFloat(std.math.clamp(@ceil(plot.width / 4), 1, 4096));
        const step = if (hi - lo <= 3600 * per_second + 1) 1 else @divFloor(hi - lo + limit - 1, limit);
        const start = @divFloor(lo + step - 1, step);
        const end = @divFloor(hi + step - 1, step);
        const current = @divFloor(@as(i64, @intFromFloat(@floor(t * per_second))), step);
        // Each choice divides 12,000. Use no more than 4,800 bins per
        // channel until individual quarter seconds are already subpixel.
        const bins: i64 = for ([_]i64{ frames, 2400, 600, 120, 40, 20, 10, 4, 2 }) |n| {
            // Keep the 1–10 second transport presets on one cache layout.
            if (n > 120 and plot.span >= 1) continue;
            if (@as(f64, @floatFromInt(n * per_second)) * plot.span <= 4800) break n;
        } else 1;
        const density: f64 = @floatFromInt(bins * per_second);
        return .{
            .start = start,
            .end = end,
            .current = std.math.clamp(current, start, end - 1),
            .first_bin = @intFromFloat(@floor(plot.first * density)),
            .last_bin = @intFromFloat(@ceil((plot.first + plot.span) * density)),
            .bins = bins,
            .step = step,
        };
    }

    fn preload(self: Window) i64 {
        if (self.step > 1) return self.end;
        return if (self.current >= self.end - per_second) self.end + per_second else self.end;
    }
};

test "wave summary covers fractional origins at one millisecond and bounds long overviews" {
    for ([_]f64{ -1e9, -0.2505, -0.0005, 0, 0.2495, 1e9 }) |first| {
        const plot: Axis = .{ .first = first, .span = 0.001, .pad = 14, .width = 632 };
        const w = Window.init(plot, first);
        try std.testing.expectEqual(frames, w.bins);
        try std.testing.expect(w.first_bin < w.last_bin and w.last_bin - w.first_bin >= 47);
        try std.testing.expect(w.start * w.bins <= w.first_bin and w.end * w.bins >= w.last_bin);
    }
    for ([_]f64{ -999999999.125, -123.5, 0, 1e9 }) |first| {
        for ([_]f32{ 1, 350, 702.5, 8192 }) |width| {
            const plot: Axis = .{ .first = first, .span = 1e6, .pad = 14, .width = width };
            const w = Window.init(plot, first);
            try std.testing.expect(w.step > 1 and w.bins == 1);
            try std.testing.expect(w.start <= w.current and w.current < w.end);
            try std.testing.expect(w.preload() - w.start <= @min(4096, @as(i64, @intFromFloat(@ceil(width / 4)))));
            try std.testing.expect(w.start * w.step >= w.first_bin and (w.end - 1) * w.step < w.last_bin);
        }
    }
}

pub const Waveform = struct {
    owner: Arena = .init(backing),
    session: ?*host.Session = null,
    space: j.S = "",
    id: i64 = 0,
    revision: i64 = 0,
    player: j.S = "",
    segments: []Segment = &.{},
    step: i64 = 1,
    channels: u16 = 0,
    loaded_at: ?u64 = null,
    pending: Lane = .{},
    requested: i64 = 0,

    pub fn deinit(self: *Waveform) void {
        self.pending.cancel();
        self.owner.deinit();
        self.* = .{};
    }

    fn bind(self: *Waveform, session: *host.Session, space: j.S, id: i64, revision: i64, player: ?j.S, window: Window) !void {
        const name = player orelse "";
        const count: usize = @intCast(window.end - window.start + per_second);
        const bins: usize = @intCast(window.bins);
        if (self.session == session and self.id == id and self.revision == revision and
            self.step == window.step and self.segments.len >= count and self.segments[0].lanes[0].len == bins and
            j.eq(self.space, space) and j.eq(self.player, name)) return;
        self.pending.cancel();
        self.session = null;
        _ = self.owner.reset(.retain_capacity);
        const a = self.owner.allocator();
        self.space = try a.dupe(u8, space);
        self.player = try a.dupe(u8, name);
        self.id = id;
        self.revision = revision;
        self.step = window.step;
        self.segments = try a.alloc(Segment, count);
        const values = try a.alloc(Bin, count * bins * 2);
        for (self.segments, 0..) |*segment, i| {
            const offset = i * bins * 2;
            segment.* = .{ .lanes = .{ values[offset..][0..bins], values[offset + bins ..][0..bins] } };
        }
        self.channels = 0;
        self.loaded_at = null;
        self.session = session;
    }

    fn slot(self: *Waveform, n: i64) *Segment {
        return &self.segments[@intCast(@mod(n, @as(i64, @intCast(self.segments.len))))];
    }

    fn advance(self: *Waveform, c: *ui.Context, window: Window) !void {
        // A zoom or jump can remove an in-flight request from the visible
        // window. Drop our own interest even if the new page is fully cached.
        const end = window.preload();
        if (self.pending.task != null and (self.requested < window.start or self.requested >= end)) self.pending.cancel();
        const count = end - window.start;
        var offset: i64 = 0;
        while (offset < count) : (offset += 1) {
            // Fill both sides of the cursor before the far ends of the page.
            const distance = @divFloor(offset + 1, 2);
            const delta = if (@mod(offset, 2) == 1) distance else -distance;
            const n = window.start + @mod(window.current - window.start + delta, count);
            if (self.slot(n).number == n) continue;
            c.frameIn(0);
            if (self.loaded_at == c.frame) return;
            self.loaded_at = c.frame;
            if (self.pending.task == null) {
                const args = try audio.audioRequest(self.session.?, c.alloc(), self.space, self.id, self.revision, n * window.step * frames, frames, self.player);
                try self.pending.submit(self.session.?, "observe", args, true);
                self.requested = n;
            }
            const result = self.pending.poll(c) orelse return;
            defer result.release();
            if (result.obsolete()) return;
            _ = try result.result;
            const sound = try audio.sound(result.raw, frames);
            if (self.channels != 0 and self.channels != sound.channels) return error.InconsistentChannels;
            self.channels = sound.channels;
            self.slot(self.requested).summarize(self.requested, sound);
            return;
        }
    }

    fn paint(self: *Waveform, c: *ui.Context, rect: ui.Rect, plot: Axis, area: ui.Rect, window: Window, t: f64, playing: bool, hover: ?f32) void {
        const colors = theme.palette(c);
        const cv = ui.canvas(c, .{ .width = .fill, .height = .fill });
        const w = rect.w;
        const h = rect.h;
        const top = area.y;
        const bottom = top + area.h;
        const cursor = plot.x(t);
        const ink = if (playing) colors.accent else colors.selected;
        for (0..51) |i| {
            const major = i % 5 == 0;
            if (!major and plot.width / 50 < 7) continue;
            const value = plot.tick(i);
            const x = plot.x(value);
            const col = colors.quiet.alpha(if (major) 0.24 else 0.09);
            cv.line(.{ .x = x, .y = top }, .{ .x = x, .y = bottom }, .{ .color = col });
        }

        // Collapse subpixel intervals into a display column, preserving the
        // peaks of short transients. Do not draw missing segments as silence.
        const columns: usize = @intFromFloat(@ceil(plot.width));
        const values = c.alloc().alloc(Bin, columns * self.channels) catch return;
        @memset(values, .{});
        var peak: f32 = 0;
        var received: i64 = 0;
        const density: f64 = @floatFromInt(window.bins * per_second);
        const stride = plot.width / (plot.span * density);
        const origin = plot.first * density;
        var n = window.start;
        while (n < window.end) : (n += 1) {
            const segment = self.slot(n);
            if (segment.number != n) continue;
            received += 1;
            const base = n * window.step * window.bins;
            const first = @max(window.first_bin, base);
            const last = @min(window.last_bin, base + window.bins);
            var index = first;
            while (index < last) : (index += 1) {
                // Clip each bin to the actual fractional start and end. A
                // sampled quarter second must never fill the unsampled gap.
                const column = (@as(f64, @floatFromInt(index)) - origin) * stride;
                // Adjacent bins must use the same computation at their shared
                // edge. Adding a rounded stride can leave a one-column gap.
                const edge = (@as(f64, @floatFromInt(index + 1)) - origin) * stride;
                if (edge <= 0 or column >= plot.width) continue;
                const left = @min(columns - 1, @as(usize, @intFromFloat(@max(0, column))));
                const right = @min(columns, @max(left + 1, @as(usize, @intFromFloat(edge))));
                for (0..self.channels) |ch| {
                    const bin = segment.lanes[ch][@intCast(index - base)];
                    peak = @max(peak, bin.high, -bin.low);
                    for (values[ch * columns ..][left..right]) |*dest| {
                        dest.high = @max(dest.high, bin.high);
                        dest.low = @min(dest.low, bin.low);
                        dest.rms = @max(dest.rms, bin.rms);
                    }
                }
            }
        }
        const lane_h = (bottom - top) / @as(f32, @floatFromInt(@max(1, self.channels)));
        const amplitude = 0.43 * lane_h;
        for (0..self.channels) |ch| {
            const y = top + lane_h * (@as(f32, @floatFromInt(ch)) + 0.5);
            cv.line(.{ .x = area.x, .y = y }, .{ .x = area.x + area.w, .y = y }, .{ .color = colors.quiet.alpha(0.48) });
            if (self.channels == 2 and w >= 220) {
                const label = ui.div(c).absolute().offset(0, y - 10).size(area.x, 20).center();
                ui.text(c, if (ch == 0) "L" else "R", colors.detail);
                label.end();
            }
            for (values[ch * columns ..][0..columns], 0..) |bin, k| {
                if (bin.high == bin.low) continue;
                const x = area.x + @as(f32, @floatFromInt(k));
                const color = if (x <= cursor) colors.active_text else colors.accent;
                const high = bin.high / peak * amplitude;
                const low = bin.low / peak * amplitude;
                const rms = bin.rms / peak * amplitude;
                cv.rect(.{ .x = x, .y = y - high, .w = 1.1, .h = @max(0.8, high - low) }, colors.dark.mix(color, 0.58), 0);
                const core = @min(high, rms);
                cv.rect(.{ .x = x, .y = y - core, .w = 1.1, .h = @max(0.6, core - @max(low, -rms)) }, color, 0);
            }
        }
        if (h > 100 and w >= 220) {
            const info = ui.div(c).absolute().offset(area.x, bottom + 5).size(area.w, 22).row().itemsCenter().clip();
            if (self.channels != 0) {
                ui.text(c, if (self.channels == 2) "立体声" else "单声道", colors.detail);
                if (w >= 320) ui.text(c, "   ·   48 kHz", colors.detail);
            }
            ui.spacer(c);
            if (w >= 440) {
                ui.textf(c, colors.detail, "可见 {d} 秒", .{plot.span});
                ui.spacer(c);
            }
            if (window.step > 1) {
                ui.text(c, "稀疏预览", colors.detail);
                if (w >= 560) ui.textf(c, colors.detail, " · 每 {d} 秒取 0.25 秒", .{@as(f64, @floatFromInt(window.step)) / per_second});
            } else if (received < window.end - window.start) {
                ui.textf(c, colors.detail, "读取波形 {d}%", .{@divFloor(100 * received, window.end - window.start)});
            } else if (peak > 0) {
                ui.textf(c, theme.tint(colors.detail, if (peak > 1) colors.selected else colors.sub), "峰值 {d:.1} dBFS", .{20 * @log10(peak)});
            } else ui.text(c, "峰值 −∞ dBFS", colors.detail);
            info.end();
        } else if (window.step > 1 and w >= 96) {
            const info = ui.div(c).absolute().offset(area.x, 3).size(area.w, 20).clip();
            ui.text(c, "稀疏预览", colors.detail);
            info.end();
        }
        if (hover) |x| cv.line(.{ .x = x, .y = top }, .{ .x = x, .y = bottom }, .{ .color = colors.text.alpha(0.7), .dash = .{ 3, 3 } });
        cv.line(.{ .x = cursor, .y = top }, .{ .x = cursor, .y = bottom }, .{ .width = 1.5, .color = ink });
        cv.triangle(.{ .x = cursor - 5, .y = top - 2 }, .{ .x = cursor + 5, .y = top - 2 }, .{ .x = cursor, .y = top + 5 }, ink, 7);
    }

    pub fn show(self: *Waveform, c: *ui.Context, session: *host.Session, space: j.S, id: i64, revision: i64, t: f64, player: ?j.S, ruler: *Ruler, playing: bool) !?f64 {
        const colors = theme.palette(c);
        const box = ui.div(c).sizeFull().bg(colors.dark).clip().control();
        defer box.end();
        c.node(box.index).layout_dependent = true;
        const it = c.interact(box.index, .{ .focusable = true });
        const first_item = c.a11y_items.items.len;
        c.adjustable(box.index, .{ .label = "音频波形", .value = Ruler.seconds(c, t) });
        for (c.a11y_items.items[first_item..]) |*item| item.target = ctl.target("transport", "waveform");
        const rect = it.rect orelse return null;
        if (rect.w < 16 or rect.h < 16) return null;
        _ = try audio.frameAt(t);
        const plot = ruler.axis(t, rect.w);
        const area = ui.Rect{
            .x = @floatCast(plot.pad),
            .y = 8,
            .w = @floatCast(plot.width),
            .h = @max(1, rect.h - @as(f32, if (rect.h > 100) 41 else 16)),
        };
        const placed = plot.window(.{ .x = rect.x, .y = rect.y + area.y, .w = rect.w, .h = area.h });
        ruler.monitor = placed;
        for (c.a11y_items.items[first_item..]) |*item| item.target.?.plot = try placed.copy(c.alloc());
        const window = Window.init(plot, t);
        try self.bind(session, space, id, revision, player, window);
        try self.advance(c, window);
        const x = std.math.clamp(@as(f64, c.input.mouse.x) - rect.x, plot.pad, plot.pad + plot.width);
        if (it.hovered) c.cursor = .crosshair;
        self.paint(c, rect, plot, area, window, t, playing, if (it.hovered) @floatCast(x) else null);
        if (it.clicked) return plot.time(x);
        return plot.step(it, c, t);
    }
};
