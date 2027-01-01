const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Value = ct.Value;

fn rowRect(w: f64, h: f64, count: usize, i: usize) Canvas.Rect {
    const step = h / @as(f64, @floatFromInt(count));
    return .{ .y = @as(f64, @floatFromInt(i)) * step, .w = w, .h = step };
}

fn drawPage(b: Canvas, r: Canvas.Rect, ink: u32, blank: bool) void {
    const pad = @min(r.w, r.h) * 0.08;
    const card = Canvas.Rect{ .x = r.x + pad, .y = r.y + pad, .w = r.w - 2 * pad, .h = r.h - 2 * pad };
    b.panel(card, pad, ink, if (blank) 0.78 else 0.17, if (blank) 1.5 else 0);
    if (blank or card.w < 5 or card.h < 12) return;
    const rows = [_]f64{ 0.55, 0.85, 0.85, 0.72, 0.85, 0.52 };
    for (rows, 0..) |end, i| {
        const y = card.y + card.h * (0.21 + @as(f64, @floatFromInt(i)) * 0.11);
        const left = card.x + card.w * 0.15;
        b.stroke(.{ .x = left, .y = y }, .{ .x = card.x + card.w * end, .y = y }, ink, 0.88, if (i == 0) 2 else 1);
    }
}

export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const targets = b.targets(c) orelse return null;
    const books = c.get(values, "books");
    const n = c.count(books);
    const window = c.get(view, "window");
    const skip: usize = @intFromFloat(c.number(window, "skip"));
    const span: usize = @intFromFloat(c.number(window, "span"));
    const step = b.w / @as(f64, @floatFromInt(span));
    const show_blanks = c.number(view, "blanks") != 0;
    for (0..span) |j| {
        if ((skip + j) % 4 == 0) b.tick(b.bounds(), step * @as(f64, @floatFromInt(j)), true);
    }
    for (0..n) |i| {
        const row = rowRect(b.w, b.h, n, i);
        const book = c.at(books, i);
        const key = c.get(book, "$id");
        const selected = c.matches(view, "book", c.slice(key) orelse return null);
        if (selected) {
            b.panel(row, 0, b.ink.accent, 0.10, 0);
            b.panel(row, 0, b.ink.accent, 0.9, 1);
        }
        const pages = c.number(book, "pages");
        const end = if (show_blanks) @ceil(pages / 4) * 4 else pages;
        const height = @min(row.h * 0.78, step * 1.55);
        const top = row.y + (row.h - height) / 2;
        for (0..span) |j| {
            const page: f64 = @floatFromInt(skip + j);
            if (page >= end) break;
            const x = step * @as(f64, @floatFromInt(j));
            drawPage(b, .{ .x = x, .y = top, .w = step, .h = height }, if (selected) b.ink.accent else b.ink.text, page >= pages);
        }
        const label = c.get(book, "name");
        if (!targets.add(.{
            .key = c.text(key) orelse return null,
            .action = "drag",
            .rect = row,
            .value = c.get(book, "pages"),
            .label = if (c.matches(book, "name", "")) null else c.text(label),
            .unit = "页",
        })) return null;
    }
    // Position is a one-based page number local to this view.
    const mark = c.number(c.get(c.request(), "position"), "page") - @as(f64, @floatFromInt(skip));
    if (mark >= 1 and mark <= @as(f64, @floatFromInt(span))) {
        const x = (mark - 0.5) * step;
        b.stroke(.{ .x = x }, .{ .x = x, .y = b.h }, b.ink.trace, 0.85, 2);
    }
    return targets.output();
}

export fn ct_interact(raw: *ct.CT, values: Value, view: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    const books = c.get(values, "books");
    const cursor = Canvas.point(c, event);
    if (c.matches(event, "phase", "down")) {
        const w = c.number(event, "width") / c.scale();
        const h = c.number(event, "height") / c.scale();
        const n = c.count(books);
        for (0..n) |i| {
            if (!Canvas.hitRect(cursor, rowRect(w, h, n, i))) continue;
            const row = c.at(books, i);
            const next = c.clone(view) orelse return null;
            c.put(next, "book", c.get(row, "$id"));
            c.put(out, "view", next);
            const start = c.object() orelse return null;
            c.put(start, "key", c.get(row, "$id"));
            c.put(start, "pages", c.get(row, "pages"));
            if (!c.putNumber(start, "x", cursor.x)) return null;
            if (!c.putNumber(start, "step", w / c.number(c.get(view, "window"), "span"))) return null;
            c.put(out, "gesture", start);
            break;
        }
    } else if (c.text(c.get(gesture, "key"))) |key| {
        const delta = @round((cursor.x - c.number(gesture, "x")) / c.number(gesture, "step"));
        const pages = @max(1, @min(96, c.number(gesture, "pages") + delta));
        const row = c.byKey(books, key) orelse return c.fail("原分册已经删除");
        if (c.number(row, "pages") == pages) return out;
        const copy = c.clone(row) orelse return null;
        if (!c.putNumber(copy, "pages", pages)) return null;
        const list = c.clone(books) orelse return null;
        c.setByKey(list, key, copy);
        const next = c.clone(values) orelse return null;
        c.put(next, "books", list);
        c.put(out, "values", next);
    }
    return out;
}
