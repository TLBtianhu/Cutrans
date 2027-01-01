const std = @import("std");
const ct = @import("cutrans");
const Workspace = ct.Workspace;
const Node = Workspace.Node;

const Page = enum { stage, inspector, cut, organize, tasks };
const Tab = struct { page: Page, title: ct.String, short: ct.String, icon: ct.String };
const tabs = [_]Tab{
    .{ .page = .stage, .title = "预览与编辑", .short = "预览", .icon = "play.rectangle" },
    .{ .page = .inspector, .title = "完整编辑器", .short = "编辑", .icon = "slider.horizontal.3" },
    .{ .page = .cut, .title = "CUT", .short = "CUT", .icon = "chevron.left.forwardslash.chevron.right" },
    .{ .page = .organize, .title = "分组与素材", .short = "分组", .icon = "folder" },
    .{ .page = .tasks, .title = "后台任务", .short = "任务", .icon = "clock" },
};

fn toolbar(ui: Workspace, page: Page, compact: bool) Node {
    const bar = ui.node(.row).number("height", 46).number("gap", 4).flag("chrome", true);
    inline for (tabs) |tab| {
        const route = @tagName(tab.page);
        const button = ui.link("tab/" ++ route, if (compact) tab.short else tab.title, route)
            .text("icon", tab.icon).flag("selected", tab.page == page);
        bar.add(if (tab.page == .tasks) button.text("badge", "jobs") else button);
    }
    return bar;
}

const Schedule = struct {
    transport: bool,
    ruler: enum { external, self, none },

    fn transportHint(c: ct.Call, presentation: ct.Value) ?bool {
        const value = c.get(presentation, "transport");
        return if (c.kind(value) == ct.abi.CT_BOOL) c.scalar(value) != 0 else null;
    }

    fn timedOutput(c: ct.Call, monitor: ct.Value) bool {
        const fields = c.get(c.get(monitor, "request"), "fields");
        const t = c.get(fields, "t");
        if (!c.matches(t, "type", "number") and !c.matches(t, "type", "integer")) return false;
        // An opaque resource can accept the caller's time without being playable.
        const player = c.slice(c.get(monitor, "player")) orelse "";
        const editor = c.slice(c.get(monitor, "editor")) orelse "";
        return c.matches(monitor, "present", "image") or c.matches(monitor, "present", "audio") or
            c.matches(monitor, "present", "av") or player.len != 0 or editor.len != 0;
    }

    fn resolve(c: ct.Call, monitor: ct.Value) Schedule {
        const editor = c.get(monitor, "editorPresentation");
        const transport = transportHint(c, editor) orelse transportHint(c, c.get(monitor, "presentation")) orelse timedOutput(c, monitor);
        return .{
            .transport = transport,
            .ruler = if (c.matches(editor, "ruler", "self"))
                .self
            else if (c.matches(editor, "ruler", "none"))
                .none
            else if (transport or c.matches(editor, "ruler", "external"))
                .external
            else
                .none,
        };
    }
};

fn stage(ui: Workspace, main: Node, width: f64, rail: f64, schedule: Schedule) void {
    const monitor = ui.column(&.{ui.node(.monitor)});
    if (schedule.ruler == .external) monitor.add(ui.node(.ruler).text("align", "monitor"));
    const compact = width < 840;
    const property_width: f64 = if (!compact) std.math.clamp(width - rail - 310, 320, 376) else if (width < 706) 248 else 272;
    main.add(ui.row(&.{ monitor, ui.node(.properties).number("width", property_width) }));
    if (schedule.transport) {
        // Leave room for the clock when shared playback adds two more buttons.
        const bar = if (width - rail - property_width < 390) main else monitor;
        bar.add(ui.node(.transport).flag("range", schedule.ruler != .none));
    }
}

fn bind(c: ct.Call, instance: ct.String, kind: ct.String) ct.Value {
    const ref = c.object();
    c.put(ref, "instance", c.str(instance));
    c.put(ref, "type", c.str(kind));
    return ref;
}

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const ui = c.workspace();
    const schedule = Schedule.resolve(c, c.get(input, "monitor"));
    const width = c.number(input, "width");
    const rail = if (width < 840) 188 else std.math.clamp(@floor(width / 4), 210, 234);
    const route = c.slice(c.get(input, "route")) orelse "";
    const page = std.meta.stringToEnum(Page, route) orelse .stage;
    const main = ui.column(&.{toolbar(ui, page, width < 760)});
    switch (page) {
        .tasks => main.add(ui.node(.jobList)),
        .organize => main.add(ui.node(.collection)),
        else => if (c.number(input, "id") == 0) {
            main.add(ui.node(.empty));
        } else if (page == .cut) {
            main.add(ui.node(.sourceText));
        } else {
            main.add(ui.node(.history));
            if (page == .stage) stage(ui, main, width, rail, schedule) else main.add(ui.node(.properties));
        },
    }
    const out = ui.root(ui.row(&.{ ui.node(.outline).number("width", rail), main }), .{
        .route = @tagName(page),
        .openRoute = @tagName(Page.stage),
        .editRoute = @tagName(Page.inspector),
        .spacebar = page == .stage and schedule.transport,
    });
    const refs = c.object();
    const monitor = bind(c, "desktop", "ct.gui/desk");
    c.put(monitor, "aspect", c.str("aspect"));
    c.put(monitor, "source", c.str("source"));
    c.put(refs, "monitor", monitor);
    if (schedule.transport or schedule.ruler != .none) {
        const transport = bind(c, "timeline", "ct.timeline/range");
        c.put(transport, "origin", c.str("first"));
        c.put(transport, "extent", c.str("span"));
        c.put(transport, "position", c.str("t"));
        c.put(refs, "transport", transport);
    }
    c.put(out, "bindings", refs);
    return out;
}
