//! What an effect does, as a picture: a frequency response to drag, input
//! level against output level, or how a sound dies away. The last two are
//! measured by running the effect itself, so they cannot drift from it.
const std = @import("std");
const ct = @import("cutrans");
const processor = @import("processor.zig");
const book = processor.book;
const d = processor.core;
const engines = processor.engines;
const warmth = processor.warmth;
const heap = processor.heap;
const Id = book.Id;
const V = ct.Value;

const kit = ct.abi;
const Canvas = *kit.CTCanvas;

pub const Kind = enum { none, response, transfer, tail };
pub fn kind(comptime id: Id) Kind {
    return switch (id) {
        .equalizer, .contour, .dynamic => .response,
        .compressor, .gate, .limiter, .ducker, .deess, .drive, .clip, .multiband => .transfer,
        .room, .plate, .echo => .tail,
        else => .none,
    };
}

// Tiny numeric glyphs keep the effect panels independent of any OS font stack.
// Their cells are physical pixels. The brush, axes and hit testing use points.
fn label(g: Canvas, next: *f64, at: f64, top: f64, words: []const u8) void {
    const letters = "0123456789+-.kHzdBsm";
    const shapes = [_]u15{ 0b111101101101111, 0b010110010010111, 0b111001111100111, 0b111001111001111, 0b101101111001001, 0b111100111001111, 0b111100111101111, 0b111001001001001, 0b111101111101111, 0b111101111001111, 0b000010111010000, 0b000000111000000, 0b000000000000010, 0b100101110101101, 0b101101111101101, 0b000111010100111, 0b001001111101111, 0b110101110101110, 0b000111100001111, 0b000111111101101 };
    const u = @max(1, @round(1.8 * g.k)) / g.k;
    const width = d.fp(words.len) * 4 * u;
    const x = @round(at * g.k) / g.k;
    const y = @round(top * g.k) / g.k;
    if (y < 2 or y + 5 * u + 2 > g.h or !std.math.isFinite(x)) return;
    if (kit.ct_label_fit(next, g.w - 2, x, width, 8) == 0) return;
    kit.ct_panel(g, .{ .x = x - 2, .y = y - 2, .w = width + 3, .h = 5 * u + 4 }, 1, g.ink.background, 0.96, 0);
    for (words, 0..) |ch, i| {
        const k = std.mem.findScalar(u8, letters, ch) orelse continue;
        const left = x + d.fp(i) * 4 * u;
        for (0..15) |bit| if (shapes[k] >> @intCast(14 - bit) & 1 == 1) {
            kit.ct_panel(g, .{ .x = left + d.fp(bit % 3) * u, .y = y + d.fp(bit / 3) * u, .w = u, .h = u }, 0, g.ink.text, 1, 0);
        };
    }
}

const reach = 24.0;
const frequency: kit.CTAxis = .{ .a = 20, .b = 20000, .start = 0, .end = 1, .logarithmic = 1 };
const gain_axis: kit.CTAxis = .{ .a = -reach - 3, .b = reach + 3, .start = 1, .end = 0, .logarithmic = 0 };
fn hzAt(x: f64) f64 {
    return kit.ct_unmap(frequency, x);
}
fn xOf(hz: f64) f64 {
    return kit.ct_map(frequency, hz);
}
fn yOf(gain: f64) f64 {
    return kit.ct_map(gain_axis, gain);
}

const Dot = struct { hz: [:0]const u8, db: [:0]const u8 = "" };
fn dots(comptime id: Id) []const Dot {
    return switch (id) {
        .equalizer => &.{ .{ .hz = "hz1", .db = "db1" }, .{ .hz = "hz2", .db = "db2" }, .{ .hz = "hz3", .db = "db3" }, .{ .hz = "hz4", .db = "db4" }, .{ .hz = "hz5", .db = "db5" }, .{ .hz = "hz6", .db = "db6" }, .{ .hz = "low", .db = "bass" }, .{ .hz = "high", .db = "air" }, .{ .hz = "hp" }, .{ .hz = "lp" } },
        .contour => &.{ .{ .hz = "hz1", .db = "db1" }, .{ .hz = "hz2", .db = "db2" }, .{ .hz = "hz3", .db = "db3" }, .{ .hz = "hz4", .db = "db4" } },
        .dynamic => &.{.{ .hz = "hz", .db = "gain" }},
        else => &.{},
    };
}

fn response(comptime id: Id, g: Canvas, v: *const book.Values, ys: []f32) void {
    const rate = 96000.0;
    var filters: [10]d.Filter = @splat(.{});
    var count: usize = 0;
    switch (id) {
        .equalizer => {
            d.eqFilters(&filters, rate, v);
            count = 10;
        },
        .contour => for (0..4) |i| {
            filters[i].set(.peak, rate, v[i * 6], v[i * 6 + 2], v[i * 6 + 1]);
            count = 4;
        },
        else => {
            filters[0].set(.peak, rate, v[0], v[1], v[2]);
            count = 1;
        },
    }
    const h: f32 = @floatCast(g.h);
    for (ys, 0..) |*y, x| {
        var power: f64 = 1;
        const w = 2 * d.pi * hzAt((@as(f64, @floatFromInt(x)) + 0.5) / d.fp(g.width)) / rate;
        for (filters[0..count]) |f| power *= f.power(w);
        y.* = @floatCast(yOf(std.math.clamp(0.5 * d.db(power), -40, 40)) * h);
    }
}

fn measure(comptime id: Id, v: *const book.Values, level: f64) f64 {
    const s = comptime book.spec(id);
    const rate = 48000.0;
    var fast = v.*;
    // The curve shows where a level settles. How fast it gets there is the
    // business of the attack and release fields.
    inline for (.{ .{ "attack", 0.1 }, .{ "release", 6 }, .{ "hold", 0 }, .{ "rms", 0 }, .{ "listen", 0 }, .{ "difference", 0 }, .{ "solo", 0 } }) |quick| {
        if (comptime s.find(quick[0])) |i| fast[i] = quick[1];
    }
    const e = engines.Engine(id).create(heap, rate, null) catch return level;
    defer e.destroy();
    e.set(&fast, 120);
    const hz: f64 = if (id == .deess or id == .ducker) v[comptime s.find("hz").?] else 1000;
    const step = 2 * d.pi * hz / rate;
    const amplitude = d.lin(level);
    var energy: f64 = 0;
    for (0..2400) |i| {
        const y = e.tick(@splat(amplitude * @sin(step * d.fp(i))), null, false);
        if (i >= 1440) energy += y[0] * y[0];
    }
    return 0.5 * d.db(2 * energy / 960);
}

const floor = -66.0;
fn transfer(comptime id: Id, g: Canvas, v: *const book.Values, ys: []f32) void {
    const points = 37;
    var out: [points]f64 = undefined;
    for (&out, 0..) |*y, i| y.* = measure(id, v, floor + 2 * d.fp(i));
    const h = g.h;
    for (ys, 0..) |*y, x| {
        const at = (d.fp(x) + 0.5) / d.fp(g.width) * (points - 1);
        const i = @min(points - 2, d.index(at));
        const db = out[i] + (out[i + 1] - out[i]) * (at - d.fp(i));
        y.* = @floatCast(h * (1 - (std.math.clamp(db, floor - 6, 12) - floor) / 72));
    }
}

fn tail(comptime id: Id, g: Canvas, v: *const book.Values, bpm: f64, ys: []f32, span: f64) void {
    const rate = 16000.0;
    const s = comptime book.spec(id);
    var wet = v.*;
    if (comptime s.find("mix")) |i| wet[i] = 100;
    if (comptime s.find("duck")) |i| wet[i] = 0;
    @memset(ys, @floatCast(g.h));
    const e = engines.Engine(id).create(heap, rate, null) catch return;
    defer e.destroy();
    e.set(&wet, bpm);
    const h = g.h;
    const total = d.index(span * rate);
    var peak: f64 = 0;
    var column: usize = 0;
    var held: f64 = 0;
    for (0..total) |i| {
        // A short click has the same colour as the hits a room answers to.
        const y = e.tick(@splat(if (i < 24) 1 - d.fp(i) / 24 else 0), null, false);
        peak = @max(peak, d.amp(y));
        const next = @min(g.width, (i + 1) * g.width / total);
        while (column < next) : (column += 1) {
            held = @max(peak, held * 0.9);
            ys[column] = @floatCast(h * std.math.clamp(-(d.db(held) + 0) / 72, 0, 1));
            peak = 0;
        }
    }
}

pub fn draw(comptime id: Id, raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const w: usize = @intFromFloat(c.number(raw.request, "width"));
    const h: usize = @intFromFloat(c.number(raw.request, "height"));
    if (w == 0 or h == 0 or w > 8192 or h > 8192) return c.fail("画幅超出范围");
    var canvas: kit.CTCanvas = undefined;
    const g = &canvas;
    if (kit.ct_canvas(raw, g) == 0) return c.fail("无法分配图像");
    const v = processor.read(id, c, values);
    const ys = heap.alloc(f32, w) catch return c.fail("无法分配曲线");
    defer heap.free(ys);
    const plot: kit.CTRect = .{ .x = 0, .y = 0, .w = g.w, .h = g.h };
    const line = @max(1 / g.k, 1);
    var buf: [16]u8 = undefined;
    var next: f64 = 2;
    const bottom = g.h - @max(1, @round(1.8 * g.k)) * 5 / g.k - 5;
    switch (comptime kind(id)) {
        .none => {},
        .response => {
            var hz_axis = frequency;
            hz_axis.end = g.w;
            var db_axis = gain_axis;
            db_axis.start = g.h;
            for ([_]f64{ 50, 100, 200, 500, 1000, 2000, 5000, 10000 }) |hz| {
                kit.ct_tick_at(g, plot, hz_axis, hz, 0, @intFromBool(hz == 100 or hz == 1000 or hz == 10000));
            }
            for ([_]f64{ -18, -12, -6, 0, 6, 12, 18 }) |db| kit.ct_tick_at(g, plot, db_axis, db, 1, @intFromBool(db == 0));
            response(id, g, &v, ys);
            kit.ct_plot(g, 0, 1 / g.k, ys.ptr, ys.len, yOf(0) * g.h, g.ink.accent, 1.8, 0.16);
            for ([_]f64{ 100, 1000, 10000 }, [_][]const u8{ "100Hz", "1kHz", "10kHz" }) |hz, name| {
                const x = kit.ct_map(hz_axis, hz);
                label(g, &next, x - 2 * d.fp(name.len) * @max(1, @round(1.8 * g.k)) / g.k, bottom, name);
            }
            if (g.h >= 86) for ([_]f64{ 12, -12 }) |db| {
                var margin: f64 = 2;
                label(g, &margin, 5, kit.ct_map(db_axis, db) + 3, if (db > 0) "+12" else "-12");
            };
            inline for (comptime dots(id)) |dot| {
                const hz = c.number(values, dot.hz);
                const db = if (dot.db.len == 0) 0 else c.number(values, dot.db);
                const x = xOf(hz) * g.w;
                const y = yOf(db) * g.h;
                if (id == .contour or id == .dynamic) {
                    const range = if (id == .dynamic) c.number(values, "range") else c.number(values, "range" ++ dot.hz[2..]);
                    const end = yOf(std.math.clamp(db + range, -reach, reach)) * g.h;
                    kit.ct_panel(g, .{ .x = x - 1.5, .y = @min(y, end), .w = 3, .h = @abs(y - end) }, 0, g.ink.selected, 0.65, 0);
                    if (range != 0) kit.ct_panel(g, .{ .x = x - 6, .y = end - 1, .w = 12, .h = 2 }, 0, g.ink.selected, 1, 0);
                }
                const edge = dot.db.len == 0 or dot.hz[0] != 'h' or dot.hz[1] != 'z';
                kit.ct_node(g, .{ .x = x, .y = y }, 6.5, @intFromBool(edge));
                kit.ct_panel(g, .{ .x = x - 2, .y = y - 2, .w = 4, .h = 4 }, 2, g.ink.background, 1, 0);
            }
        },
        .transfer => {
            const input: kit.CTAxis = .{ .a = floor, .b = floor + 72, .start = 0, .end = g.w, .logarithmic = 0 };
            const output: kit.CTAxis = .{ .a = floor, .b = floor + 72, .start = g.h, .end = 0, .logarithmic = 0 };
            for ([_]f64{ -60, -48, -36, -24, -12, 0 }) |db| {
                kit.ct_tick_at(g, plot, input, db, 0, @intFromBool(db == 0));
                kit.ct_tick_at(g, plot, output, db, 1, @intFromBool(db == 0));
            }
            var x: f64 = 0;
            while (x < g.w) : (x += 8) {
                kit.ct_stroke(g, .{ .x = x, .y = g.h * (1 - x / g.w) }, .{ .x = x + 4, .y = g.h * (1 - (x + 4) / g.w) }, g.ink.muted, 0.7, line);
            }
            transfer(id, g, &v, ys);
            kit.ct_plot(g, 0, 1 / g.k, ys.ptr, ys.len, g.h, g.ink.accent, 1.8, 0.12);
            if (comptime book.spec(id).find("threshold")) |t| {
                const mark = kit.ct_map(input, v[t]);
                kit.ct_panel(g, .{ .x = mark - 0.5, .y = 0, .w = line, .h = g.h }, 0, g.ink.selected, 1, 0);
            }
            for ([_]f64{ -48, -24, 0 }) |db| label(g, &next, kit.ct_map(input, db) - 12, bottom, std.fmt.bufPrint(&buf, "{d}dB", .{db}) catch "");
        },
        .tail => {
            const bpm = processor.tempo(c, values);
            const span = std.math.clamp(warmth.seconds(id, &v, bpm) * 0.8, 0.4, 6);
            const step: f64 = if (span > 3) 1 else if (span > 1.2) 0.5 else 0.1;
            const seconds: kit.CTAxis = .{ .a = 0, .b = span, .start = 0, .end = g.w, .logarithmic = 0 };
            var t = step;
            while (t < span) : (t += step) kit.ct_tick_at(g, plot, seconds, t, 0, 0);
            kit.ct_grid(g, plot, .{ .x = 0, .y = 0 }, 0, g.h / 6);
            tail(id, g, &v, bpm, ys, span);
            kit.ct_plot(g, 0, 1 / g.k, ys.ptr, ys.len, g.h, g.ink.accent, 1.8, 0.22);
            t = step;
            while (t < span) : (t += step) label(g, &next, kit.ct_map(seconds, t) + 4, bottom, std.fmt.bufPrint(&buf, "{d:.1}s", .{t}) catch "");
        },
    }
    return g.image;
}

/// Drag a point: sideways for the frequency, up and down for the gain.
pub fn interact(comptime id: Id, raw: *ct.CT, values: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const list = comptime dots(id);
    const spec = comptime book.spec(id);
    const x = c.number(event, "x") / c.number(event, "width");
    const y = c.number(event, "y") / c.number(event, "height");
    const reply = c.object();
    if (reply == null) return null;
    var held: usize = list.len;
    if (c.matches(event, "phase", "down")) {
        const next = c.object();
        if (next == null) return null;
        var points: [list.len]kit.CTPoint = undefined;
        inline for (list, 0..) |dot, i| {
            points[i] = .{ .x = xOf(c.number(values, dot.hz)) * c.number(event, "width") / c.scale(), .y = yOf(if (dot.db.len == 0) 0 else c.number(values, dot.db)) * c.number(event, "height") / c.scale() };
        }
        const hit = kit.ct_hit_nodes(kit.ct_point(raw, event), &points, points.len, 16);
        if (hit >= 0) held = @intCast(hit);
        if (!c.putNumber(next, "dot", @floatFromInt(held))) return null;
        c.put(reply, "gesture", next);
    } else held = @intFromFloat(c.number(gesture, "dot"));
    if (held >= list.len) return reply;
    const next = c.clone(values);
    if (next == null) return null;
    inline for (list, 0..) |dot, i| if (i == held) {
        const hz = comptime spec.controls[spec.find(dot.hz).?];
        if (!c.putNumber(next, dot.hz, @round(std.math.clamp(hzAt(x), hz.low, hz.high)))) return null;
        if (dot.db.len != 0) {
            const gain = comptime spec.controls[spec.find(dot.db).?];
            const db = kit.ct_unmap(gain_axis, y);
            if (!c.putNumber(next, dot.db, @round(std.math.clamp(db, gain.low, gain.high) * 10) / 10)) return null;
        }
    };
    c.put(reply, "values", next);
    return reply;
}
