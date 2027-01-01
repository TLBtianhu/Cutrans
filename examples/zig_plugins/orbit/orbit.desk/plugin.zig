const std = @import("std");
const ct = @import("cutrans");
const UI = ct.Workspace;
const Node = UI.Node;

// Window-local route: page, monitor side, ruler position, transport position.
const Route = [4:0]u8;
fn link(ui: UI, route: Route, key: ct.String, title: ct.String, index: usize, value: u8) Node {
    var next = route;
    next[index] = value;
    return ui.link(key, title, &next).flag("selected", route[index] == value);
}

fn swap(ui: UI, route: Route, key: ct.String, title: ct.String, index: usize) Node {
    return link(ui, route, key, title, index, if (route[index] == '1') '0' else '1')
        .flag("selected", route[index] == '1');
}

fn preview(ui: UI, view_id: ct.String, portrait: bool, edit: bool) Node {
    const position = ui.call.object();
    ui.call.put(position, "t", ui.call.num(1.5));
    const view = ui.surface(if (portrait) "vertical" else "square", "orbit", view_id)
        .number("aspect", if (portrait) 9.0 / 16.0 else 1)
        .text("cursor", "t")
        .put("position", position);
    const image = if (edit) view.text("editor", "orbit.ident/place") else view;
    return ui.column(&.{
        ui.label(if (portrait) "竖屏   9∶16" else "方形   1∶1").number("height", 24),
        image,
    });
}

fn workspace(c: ct.Call, input: ct.Value) ct.Value {
    const ui = c.workspace();
    const w = c.number(input, "width");
    const narrow = w < 860;
    const id = c.number(input, "id");
    if (!(id >= 0 and id <= 9007199254740991 and @floor(id) == id)) return c.fail("无效的合成编号");
    const active = id > 0;
    // The two surfaces keep a per-composition cursor even after a trip to the outline.
    var storage: [32]u8 = undefined;
    const text = std.fmt.bufPrint(&storage, "proof-{d}\x00", .{@as(u64, @intFromFloat(id))}) catch return null;
    const view_id = text[0 .. text.len - 1 :0];
    var r: Route = "p000".*;
    if (c.slice(c.get(input, "route"))) |s| {
        if (s.len == 4) @memcpy(r[0..4], s);
    }
    if (!active) r[0] = 'b';
    const open: Route = .{ 'p', r[1], r[2], r[3] };
    const form: Route = .{ 'f', r[1], r[2], r[3] };
    const nav = ui.node(.row).number("height", 41).number("gap", 6).number("padding", 5).flag("chrome", true);
    if (!narrow) nav.add(ui.label("ORBIT    /    对版台"));
    nav.add(link(ui, r, "orbit.browse", "合成", 0, 'b'));
    if (active) {
        nav.add(link(ui, r, "orbit.proof", "对版", 0, 'p'));
        nav.add(link(ui, r, "orbit.place", "星球定位", 0, 'e'));
        nav.add(link(ui, r, "orbit.form", "参数", 0, 'f'));
        nav.add(ui.node(.spacer));
        nav.add(ui.command("orbit.undo", "撤销", "undo", null));
        nav.add(ui.command("orbit.redo", "重做", "redo", null));
    }
    const body = ui.column(&.{nav});
    const options = UI.Options{ .route = &r, .openRoute = &open, .editRoute = &form, .spacebar = true };
    if (!active) {
        body.add(ui.row(&.{ ui.node(.outline).number("width", 232), ui.node(.empty) }));
        return ui.root(body, options);
    }

    const pair = r[0] == 'p' or r[0] == 'e';
    const tools = ui.node(.row).number("height", 40).number("gap", 6).number("padding", 5);
    tools.add(swap(ui, r, "orbit.side", if (narrow and pair) "监看换行" else "监看换边", 1));
    tools.add(swap(ui, r, "orbit.ruler", "标尺置顶", 2));
    tools.add(swap(ui, r, "orbit.transport", "控制置顶", 3));
    if (pair) {
        tools.add(ui.node(.spacer));
        if (!narrow) tools.add(ui.label(if (r[0] == 'e') "拖动星球，两个画幅同步调整" else "两幅共用对版游标"));
    }
    body.add(tools);
    const row = ui.node(if (narrow and pair) .column else .row).number("gap", 8).number("padding", 6);
    const monitor = ui.node(.monitor);
    if (r[1] == '0') row.add(monitor);
    if (pair) {
        const tiles = ui.row(&.{ preview(ui, view_id, false, r[0] == 'e'), preview(ui, view_id, true, r[0] == 'e') })
            .number("gap", 6);
        row.add(tiles);
    } else if (r[0] == 'f') {
        row.add(ui.node(.properties).number("width", @min(360, w * 0.5)));
    } else {
        row.add(ui.node(.outline).number("width", @min(254, w * 0.5)));
    }
    if (r[1] == '1') row.add(monitor);

    if (r[3] == '1') body.add(ui.node(.transport));
    if (r[2] == '1') body.add(ui.node(.ruler));
    body.add(row);
    if (r[2] == '0') body.add(ui.node(.ruler));
    if (r[3] == '0') body.add(ui.node(.transport));
    const result = ui.root(body, options) orelse return null;
    const bindings = c.object() orelse return null;
    const transport = c.object() orelse return null;
    if (!c.putText(transport, "type", "orbit.desk/window") or
        !c.putText(transport, "instance", "window") or
        !c.putText(transport, "origin", "first") or
        !c.putText(transport, "extent", "span") or
        !c.putText(transport, "position", "t")) return null;
    c.put(bindings, "transport", transport);
    c.put(result, "bindings", bindings);
    return result;
}

fn canvas(c: ct.Call, input: ct.Value) ct.Value {
    const w = c.number(input, "width");
    const h = c.number(input, "height");
    const aspect = c.number(input, "aspect");
    if (w <= 0 or h <= 0 or aspect <= 0) return c.fail("需要有效的画幅和宽高比");
    const rim = @min(6, @min(w, h) / 36);
    const dh = @min(h - 2 * rim, (w - 2 * rim) / aspect);
    const dw = dh * aspect;
    const result = c.object() orelse return null;
    if (!c.putNumber(result, "width", dw) or !c.putNumber(result, "height", dh) or
        !c.putNumber(result, "x", (w - dw) / 2) or !c.putNumber(result, "y", (h - dh) / 2)) return null;
    return result;
}

fn schema(c: ct.Call, input: ct.Value) ct.Value {
    const ui = c.workspace();
    if (c.matches(input, "plugin", "orbit.ident")) {
        return ui.layout(ui.column(&.{
            ui.group("画幅内的位置", &.{ ui.field("/x", .slider), ui.field("/y", .slider) }),
            ui.group("星体与轨道", &.{ ui.field("/size", .slider), ui.field("/period", .number) }),
        }));
    }
    const result = c.object() orelse return null;
    c.put(result, "layout", c.get(input, "ui"));
    return result;
}

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    if (c.matches(c.request(), "service", "gui")) return workspace(c, input);
    if (c.matches(c.request(), "service", "canvas")) return canvas(c, input);
    return schema(c, input);
}
