const ct = @import("cutrans");
const Canvas = ct.Canvas;
const V = ct.Value;

export fn ct_render(raw: *ct.CT, _: V) V {
    return (ct.Call{ .raw = raw }).object();
}

export fn ct_draw(raw: *ct.CT, _: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const range = Canvas.TimeRange.read(c, c.get(view, "range"));
    const log = c.matches(view, "mode", "log");
    // Asymmetric, fractional, size-dependent insets. No knowledge of GUI margins.
    const left = @min(b.w / 4, @floor(b.w / 8) + 0.25);
    const right = @min(b.w / 4, @floor(b.w / 16) + 0.5);
    const rect = Canvas.Rect{
        .x = left,
        .y = b.h / 8,
        .w = b.w - left - right,
        .h = b.h * 0.75,
    };
    const p = Canvas.Plot{
        .rect = rect,
        .a = if (log) range.first + range.span else range.first,
        .b = if (log) range.first else range.first + range.span,
        .mapping = if (log) .log else if (c.matches(view, "mode", "pick")) .pick else .linear,
    };
    b.panel(rect, 0, 0x153643, 1, 0);
    const axis = p.axis() orelse {
        const targets = b.targets(c) orelse return null;
        if (!targets.add(.{ .rect = rect, .key = "front", .action = "select" })) return null;
        return targets.withPlot(p);
    };
    const x = axis.map(c.number(c.request(), "t"));
    b.panel(.{ .x = x - 1, .y = rect.y, .w = 2, .h = rect.h }, 0, 0xf48a08, 1, 0);
    const out = c.object() orelse return null;
    c.put(out, "output", b.image);
    c.put(out, "plot", p.value(c) orelse return null);
    return out;
}

export fn ct_interact(raw: *ct.CT, _: V, _: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    const p = Canvas.Plot.read(c, event) orelse return c.fail("MissingPlot");
    const at = Canvas.point(c, event);
    if (c.matches(event, "phase", "down")) {
        if (!Canvas.hitRect(at, p.rect) and at.x != p.rect.x + p.rect.w) return reply;
        const g = c.object() orelse return null;
        c.put(g, "plot", c.get(event, "plot"));
        if (p.axis()) |axis| {
            if (!c.putNumber(g, "seekTo", axis.unmap(at.x))) return null;
        } else if (!c.putText(g, "selected", "front")) return null;
        c.put(reply, "gesture", g);
    } else if (c.get(gesture, "plot")) |pressed| {
        const current = c.get(event, "plot");
        inline for (.{ "x", "y", "w", "h" }) |field| {
            if (c.number(current, field) != c.number(pressed, field)) return c.fail("ReplacedPlot");
        }
        if (c.matches(event, "phase", "up")) {
            const pos = c.clone(c.get(c.request(), "position")) orelse return null;
            if (c.get(gesture, "seekTo")) |t| c.put(pos, "t", t) else c.put(pos, "picked", c.get(gesture, "selected"));
            c.put(reply, "position", pos);
        }
    }
    return reply;
}
