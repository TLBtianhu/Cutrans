const ct = @import("cutrans");

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    if (c.matches(c.request(), "service", "gui")) return workspace(c, input);
    if (c.matches(c.request(), "service", "canvas")) return fit(c, input);
    if (c.matches(c.request(), "service", "schema")) {
        // Respect the author's layout. A JSON null selects the automatic form.
        const out = c.object() orelse return null;
        c.put(out, "layout", c.get(input, "ui"));
        c.put(out, "bounded", c.str("slider"));
        return out;
    }
    return c.fail("未声明的服务");
}

fn workspace(c: ct.Call, input: ct.Value) ct.Value {
    const ui = c.workspace();
    const browse = c.matches(input, "route", "browse") or c.number(input, "id") == 0;
    const text = !browse and c.matches(input, "route", "text");
    const toolbar = ui.row(&.{
        ui.link("desk.browse", "合成", "browse").flag("selected", browse),
        ui.link("desk.edit", "调节", "edit").flag("selected", !browse and !text),
        ui.link("desk.text", "源码", "text").flag("selected", text),
        ui.node(.spacer),
        ui.command("desk.undo", "撤销", "undo", null),
    }).number("height", 42).number("padding", 6).flag("chrome", true);

    const body = if (browse)
        ui.node(.outline)
    else if (text)
        ui.node(.sourceText)
    else if (c.number(input, "width") < 760)
        ui.column(&.{ ui.node(.monitor), ui.node(.properties) })
    else
        ui.row(&.{
            ui.column(&.{ ui.node(.monitor), ui.node(.ruler), ui.node(.transport) }),
            ui.node(.properties).number("width", 320),
        });
    return ui.root(ui.column(&.{ toolbar, body }), .{ .openRoute = "edit", .editRoute = "edit" });
}

fn fit(c: ct.Call, input: ct.Value) ct.Value {
    const w = c.number(input, "width");
    const h = c.number(input, "height");
    const aspect = c.number(input, "aspect");
    if (!(w > 0 and h > 0 and aspect > 0)) return c.fail("画布尺寸与比例必须为正数");
    const width = @min(w, h * aspect);
    const height = @min(h, w / aspect);
    const rect = c.object() orelse return null;
    if (!c.putNumber(rect, "x", (w - width) / 2) or
        !c.putNumber(rect, "y", (h - height) / 2) or
        !c.putNumber(rect, "width", width) or
        !c.putNumber(rect, "height", height)) return null;
    return rect;
}
