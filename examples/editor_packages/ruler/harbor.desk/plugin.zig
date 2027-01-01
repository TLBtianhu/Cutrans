const ct = @import("cutrans");
const Value = ct.Value;

// Follow the editor's declared window instance. The presence of that binding
// says nothing about whether the editor will draw the ruler itself.
export fn ct_service(raw: *ct.CT, input: Value) Value {
    const c = ct.Call{ .raw = raw };
    const ui = c.workspace();
    const monitor = c.get(input, "monitor");
    const window = c.get(c.get(monitor, "bindings"), "window");
    const hint = c.get(monitor, "editorPresentation");
    const own = c.matches(hint, "ruler", "self");
    const wide = c.matches(window, "instance", "overview");
    const browse = c.number(input, "id") == 0 or c.matches(input, "route", "list");
    const body = ui.node(.column);
    if (browse) {
        body.add(ui.node(.outline));
    } else {
        body.add(ui.row(&.{
            ui.link("harbor.list", "灯标列表", "list"),
            ui.label(if (own) "点标尺定位，横向拖动曲线调整最亮时刻" else if (wide) "独立概览 · 上下拖动调整峰值亮度" else "共用取景 · 上下拖动调整峰值亮度"),
            ui.node(.spacer),
            ui.command("harbor.undo", "撤销", "undo", null),
        }).number("height", 42).number("padding", 6).flag("chrome", true));
        body.add(ui.node(.monitor));
        if (!own and !c.matches(hint, "ruler", "none")) body.add(ui.node(.ruler));
        body.add(ui.node(.transport));
    }
    const out = ui.root(body, .{ .openRoute = "edit", .editRoute = "edit" }) orelse return null;
    const bindings = c.object() orelse return null;
    const stage = c.object() orelse return null;
    if (!c.putText(stage, "type", "harbor.desk/stage") or !c.putText(stage, "instance", "bridge") or
        !c.putText(stage, "aspect", "screen") or !c.putText(stage, "source", "channel")) return null;
    c.put(bindings, "monitor", stage);
    const transport = c.object() orelse return null;
    if (!c.putText(transport, "type", "harbor.range/sweep") or !c.putText(transport, "instance", if (wide) "overview" else "watch") or
        !c.putText(transport, "origin", "offset") or !c.putText(transport, "extent", "duration") or
        !c.putText(transport, "position", "t")) return null;
    c.put(bindings, "transport", transport);
    c.put(out, "bindings", bindings);
    return out;
}
