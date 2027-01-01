// Build values for the gui and schema services. No retained widget state.
const ct = @import("Cutrans.zig");
const Workspace = @This();
const String = ct.String;
const Value = ct.Value;

call: ct.Call,

pub const Kind = enum {
    row,
    column,
    label,
    spacer,
    button,
    surface,
    outline,
    history,
    monitor,
    ruler,
    transport,
    properties,
    sourceText,
    collection,
    jobList,
    empty,
    // Only inside an attribute layout. See Interface.md.
    group,
    field,
    list,
    action,
    canvas,
};

pub const Node = struct {
    call: ct.Call,
    value: Value,

    /// Write an extra property, retaining a null node on allocation failure.
    pub fn put(n: Node, name: String, v: Value) Node {
        if (n.value == null or v == null) return .{ .call = n.call, .value = null };
        n.call.put(n.value, name, v);
        return n;
    }

    pub fn text(n: Node, name: String, s: String) Node {
        return n.put(name, n.call.str(s));
    }

    pub fn number(n: Node, name: String, x: f64) Node {
        return n.put(name, n.call.num(x));
    }

    pub fn flag(n: Node, name: String, enabled: bool) Node {
        return n.put(name, n.call.boolean(enabled));
    }

    /// For data-dependent loops. Build a tree, never attach an ancestor.
    pub fn add(n: Node, child: Node) void {
        const c = n.call;
        if (child.value == null or n.value == null) {
            _ = c.fail("无法创建组件");
            return;
        }
        const children = c.get(n.value, "children") orelse blk: {
            const list = c.array() orelse {
                _ = c.fail("无法创建子组件列表");
                return;
            };
            c.put(n.value, "children", list);
            break :blk list;
        };
        c.append(children, child.value);
    }
};

pub fn node(ui: Workspace, kind: Kind) Node {
    const n = Node{ .call = ui.call, .value = ui.call.object() };
    return n.text("kind", @tagName(kind));
}

fn container(ui: Workspace, kind: Kind, children: []const Node) Node {
    const n = ui.node(kind);
    for (children) |child| n.add(child);
    return n;
}

pub fn row(ui: Workspace, children: []const Node) Node {
    return ui.container(.row, children);
}

pub fn column(ui: Workspace, children: []const Node) Node {
    return ui.container(.column, children);
}

pub fn label(ui: Workspace, title: String) Node {
    return ui.node(.label).text("text", title);
}

pub fn surface(ui: Workspace, key: String, observer: String, view: String) Node {
    return ui.node(.surface).text("key", key).text("observer", observer).text("viewId", view);
}

fn button(ui: Workspace, key: String, title: String) Node {
    return ui.node(.button).text("key", key).text("text", title);
}

pub fn link(ui: Workspace, key: String, title: String, to: String) Node {
    return ui.button(key, title).text("to", to);
}

pub fn event(ui: Workspace, key: String, title: String, name: String) Node {
    return ui.button(key, title).text("event", name);
}

/// Pass null for an empty args object. The window supplies the space.
pub fn command(ui: Workspace, key: String, title: String, op: String, args: Value) Node {
    const cmd = Node{ .call = ui.call, .value = ui.call.object() };
    const message = cmd.text("op", op).put("args", args orelse ui.call.object());
    return ui.button(key, title).put("command", message.value);
}

pub const Options = struct {
    route: ?String = null,
    openRoute: ?String = null,
    editRoute: ?String = null,
    chrome: ?bool = null,
    spacebar: ?bool = null,
};

/// Null options omit the property. An empty route explicitly resets it.
pub fn root(ui: Workspace, body: Node, options: Options) Value {
    var out = Node{ .call = ui.call, .value = ui.call.object() };
    out = out.put("root", body.value);
    if (options.route) |s| out = out.text("route", s);
    if (options.openRoute) |s| out = out.text("openRoute", s);
    if (options.editRoute) |s| out = out.text("editRoute", s);
    if (options.chrome) |b| out = out.flag("chrome", b);
    if (options.spacebar) |b| out = out.flag("spacebar", b);
    return out.value;
}

pub const Control = enum { auto, number, slider, knob, toggle, segments, menu, text };

pub fn field(ui: Workspace, path: String, control: Control) Node {
    return ui.node(.field).text("path", path).text("control", @tagName(control));
}

pub fn group(ui: Workspace, title: String, children: []const Node) Node {
    return ui.container(.group, children).text("title", title);
}

pub fn canvas(ui: Workspace, editor: String, height: u16) Node {
    return ui.node(.canvas).text("editor", editor).number("height", @floatFromInt(height));
}

/// Use as the response of a schema service. For gui, use root instead.
pub fn layout(ui: Workspace, body: Node) Value {
    const out = Node{ .call = ui.call, .value = ui.call.object() };
    return out.put("layout", body.value).value;
}
