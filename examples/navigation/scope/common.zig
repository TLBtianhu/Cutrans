const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Range = Canvas.TimeRange;

/// A positive triangle followed by a narrower negative one of equal area, then silence.
pub const Signal = struct {
    period: f64,
    level: f64,

    pub fn read(c: ct.Call, values: ct.Value) Signal {
        return .{ .period = c.number(values, "period"), .level = c.number(values, "level") };
    }

    pub fn sample(s: Signal, t: f64) f64 {
        const cycle = t / s.period;
        const p = cycle - @floor(cycle);
        return s.level * (@max(0, 0.5 - 2 * @abs(p - 0.25)) - @max(0, 1 - 8 * @abs(p - 0.625)));
    }
};

/// Compute each column's true extrema even when a pixel spans many periods.
/// The two breakpoints at the peaks and the endpoints suffice.
fn waveform(b: *const Canvas, axis: Canvas.Axis, body: Canvas.Rect, s: Signal) void {
    const y0 = body.y + body.h * 0.5;
    const amp = body.h * 0.43;
    b.stroke(.{ .x = 0, .y = y0 }, .{ .x = b.w, .y = y0 }, b.ink.muted, 0.5, 1);
    var ta = axis.a;
    var a = s.sample(ta);
    for (0..b.width) |i| {
        const x = @as(f64, @floatFromInt(i + 1)) / b.k;
        const tb = axis.unmap(x);
        const z = s.sample(tb);
        const lo = if (@ceil(ta / s.period - 0.625) <= tb / s.period - 0.625) -s.level else @min(a, z);
        const hi = if (@ceil(ta / s.period - 0.25) <= tb / s.period - 0.25) s.level * 0.5 else @max(a, z);
        b.panel(.{
            .x = x - 1 / b.k,
            .y = y0 - hi * amp - 0.6,
            .w = 1 / b.k,
            .h = (hi - lo) * amp + 1.2,
        }, 0, b.ink.trace, 1, 0);
        a = z;
        ta = tb;
    }
}

// Three by five digits, minus and decimal point. Tick rounding affects labels only.
const glyphs = [_]u16{
    0b111_101_101_101_111, 0b010_110_010_010_111, 0b111_001_111_100_111,
    0b111_001_111_001_111, 0b101_101_111_001_001, 0b111_100_111_001_111,
    0b111_100_111_101_111, 0b111_001_010_010_010, 0b111_101_111_101_111,
    0b111_101_111_001_111, 0b000_000_111_000_000, 0b000_000_000_000_010,
};

fn label(b: *const Canvas, t: f64, x: f64, y: f64, size: f64, decimals: u8, left: *f64) void {
    var scale: f64 = 1;
    for (0..decimals) |_| scale *= 10;
    var digits: [24]u8 = undefined;
    var n: usize = 0;
    var total: u64 = @intFromFloat(@round(@abs(t) * scale));
    const negative = t < 0 and total != 0;
    while (true) {
        digits[n] = @intCast(total % 10);
        n += 1;
        total /= 10;
        if (decimals > 0 and n == decimals) {
            digits[n] = 11;
            n += 1;
            continue;
        }
        if (total == 0 and n > decimals) break;
    }
    if (negative) {
        digits[n] = 10;
        n += 1;
    }
    const width = @as(f64, @floatFromInt(n * 4 - 1)) * size;
    const origin = @max(1, @min(b.w - width - 1, x - width / 2));
    if (!Canvas.labelFit(left, b.w, origin, width, 6)) return;
    for (0..n) |i| {
        const glyph = glyphs[digits[n - 1 - i]];
        for (0..15) |j| {
            if (glyph & (@as(u16, 1) << @intCast(14 - j)) == 0) continue;
            b.panel(.{
                .x = origin + @as(f64, @floatFromInt(i * 4 + j % 3)) * size,
                .y = y + @as(f64, @floatFromInt(j / 3)) * size,
                .w = size,
                .h = size,
            }, 0, b.ink.text, 1, 0);
        }
    }
}

fn ruler(b: *const Canvas, r: Range, top: f64, guides: bool, with_wave: bool) void {
    const axis = r.axis(b.bounds());
    const size: f64 = if (with_wave or b.w < 450) 2 else 3;
    const desired = r.span * @min(1.0, 44 * size / b.w);
    var unit: f64 = 0.000001;
    var decimals: u8 = 6;
    while (unit * 10 <= desired) {
        unit *= 10;
        decimals -|= 1;
    }
    const major = unit * (if (desired >= unit * 5) @as(f64, 5) else if (desired >= unit * 2) @as(f64, 2) else 1);
    const minor = major / 5;
    const start = @ceil(r.first / minor);
    const count: usize = @intFromFloat(@ceil(r.span / minor) + 1);
    var left: f64 = 0;
    const baseline = top - 1;
    for (0..count) |i| {
        const index = start + @as(f64, @floatFromInt(i));
        const t = index * minor;
        const x = axis.map(t);
        if (x < -0.01 or x >= b.w) continue;
        const primary = @rem(index, 5) == 0;
        if (primary and top > 8 * size) label(b, t, x, top * 0.12, size, decimals, &left);
        if (guides and primary) {
            b.stroke(.{ .x = x, .y = top }, .{ .x = x, .y = b.h }, b.ink.major, 0.48, 1);
        }
        const tick_h = top * (if (primary) @as(f64, 0.42) else 0.18);
        b.tick(.{ .y = baseline - tick_h, .w = b.w, .h = tick_h }, x, primary);
    }
    b.stroke(.{ .x = 0, .y = baseline }, .{ .x = b.w, .y = baseline }, b.ink.major, 1, 1);
}

pub fn draw(c: ct.Call, values: ct.Value, view: ct.Value, with_wave: bool) ct.Value {
    const b = Canvas.init(c) orelse return null;
    const r = Range.read(c, c.get(view, "range"));
    const axis = r.axis(b.bounds());
    const top = if (with_wave) @min(36, b.h * 0.4) else b.h * 0.65;
    b.panel(.{ .w = b.w, .h = top }, 0, b.ink.accent, 0.055, 0);
    ruler(&b, r, top, c.number(view, "guides") != 0, with_wave);
    if (with_wave) waveform(&b, axis, .{ .w = b.w, .y = top, .h = b.h - top }, Signal.read(c, values));
    const time = c.get(c.get(c.request(), "position"), "t");
    const cursor = if (c.kind(time) == ct.abi.CT_NUMBER) time else null;
    if (cursor) |current| {
        const x = axis.map(c.scalar(current));
        if (x >= 0 and x < b.w) {
            b.stroke(.{ .x = x, .y = top * 0.5 }, .{ .x = x, .y = b.h }, b.ink.accent, 1, 1.5);
            b.node(.{ .x = x, .y = top - 1 }, 4, true);
        }
    }
    const targets = b.targets(c) orelse return null;
    if (!targets.add(.{ .key = "/time", .action = "seek", .rect = b.bounds(), .label = "点按定位", .unit = "s", .value = cursor })) return null;
    if (!targets.add(.{ .key = "/range", .action = "pan", .rect = b.bounds(), .label = "横拖平移", .unit = "s", .value = c.num(r.first) })) return null;
    if (!targets.add(.{ .key = "/range", .action = "zoom", .rect = b.bounds(), .label = "纵拖缩放", .unit = "s", .value = c.num(r.span) })) return null;
    return targets.output();
}

pub fn interact(c: ct.Call, view: ct.Value, event: ct.Value, gesture: ct.Value) ct.Value {
    const reply = c.object() orelse return null;
    const p = Canvas.point(c, event);
    if (c.matches(event, "phase", "down")) {
        const width = c.number(event, "width") / c.scale();
        const r = Range.read(c, c.get(view, "range"));
        _ = Range.beginSeek(c, reply, r.axis(.{ .w = width }).unmap(p.x)) orelse return null;
        const g = c.get(reply, "gesture") orelse return null;
        if (!c.putNumber(g, "x", p.x) or !c.putNumber(g, "y", p.y) or !c.putNumber(g, "width", width)) return null;
        c.put(g, "range", c.get(view, "range"));
        return reply;
    }
    const dx = p.x - c.number(gesture, "x");
    const dy = p.y - c.number(gesture, "y");
    var mode = c.number(gesture, "axis");
    if (mode == 0) {
        if (@max(@abs(dx), @abs(dy)) < 3) return Range.endSeek(c, reply, event, gesture);
        mode = if (@abs(dx) >= @abs(dy)) 1 else 2;
        const g = c.clone(gesture) orelse return null;
        if (!c.putNumber(g, "axis", mode)) return null;
        c.put(reply, "gesture", g);
    }
    // Recompute from the original range, also when the user drags back to the start.
    const r = Range.read(c, c.get(gesture, "range"));
    var result = if (mode == 1)
        r.pan(-dx * r.span / c.number(gesture, "width"))
    else
        r.zoom(c.number(gesture, "seekTo"), @min(1e6, @max(0.001, r.span * @exp2(dy / 80))));
    result.first = @min(1e9, @max(-1e9, result.first));
    const copy = c.clone(view) orelse return null;
    c.put(copy, "range", result.value(c) orelse return null);
    c.put(reply, "view", copy);
    return reply;
}
