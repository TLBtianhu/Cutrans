const ct = @import("cutrans");

// Each booklet starts on a fresh folded sheet. Unused sides cannot be pooled.
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const books = c.get(values, "books");
    var sheets: f64 = 0;
    var blanks: f64 = 0;
    for (0..c.count(books)) |i| {
        const pages = c.number(c.at(books, i), "pages");
        const paper = @ceil(pages / 4);
        sheets += paper;
        blanks += 4 * paper - pages;
    }
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "sheets", sheets) or !c.putNumber(out, "blanks", blanks)) return null;
    return out;
}
