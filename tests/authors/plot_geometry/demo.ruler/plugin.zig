const ct = @import("cutrans");

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const ui = c.workspace();
    const free = c.matches(input, "route", "free");
    // Mount the ruler first. The monitor is narrower and offset by its parent.
    const ruler = ui.node(.ruler);
    const body = ui.column(&.{
        ui.link("example.toggle", if (free) "跟随画面" else "独立标尺", if (free) "shared" else "free").number("height", 44),
        if (free) ruler.text("align", "control") else ruler,
        ui.row(&.{ui.node(.monitor)}).number("padding", 22),
    });
    const out = ui.root(body, .{}) orelse return null;
    const bindings = c.object() orelse return null;
    const range = c.object() orelse return null;
    if (!c.putText(range, "type", "ct.timeline/range") or
        !c.putText(range, "instance", "timeline") or
        !c.putText(range, "origin", "first") or
        !c.putText(range, "extent", "span") or
        !c.putText(range, "position", "t")) return null;
    c.put(bindings, "transport", range);
    c.put(out, "bindings", bindings);
    return out;
}
