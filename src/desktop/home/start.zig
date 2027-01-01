//! Environment browser, session spaces and explicit requests to resume editing.
const nui = @import("nanoui");
const ui = nui.ui;
const host = @import("session");
const j = host.j;
const inspector = @import("inspector");
const T = inspector.theme;
const recent = @import("recent.zig");
const S = j.S;
const ctl = @import("../controls.zig");
const button = ctl.button;
const eq = j.eq;
const Desk = @import("../studio.zig").Desk;

pub fn envLabel(s: S) S {
    return if (s.len == 0) "临时空间" else s;
}

pub fn open(d: *Desk, c: *ui.Context, name: S) !void {
    try openEnvironment(d, c, name, false);
}

fn openEnvironment(d: *Desk, c: *ui.Context, name: S, restore: bool) !void {
    if (d.command.task == null) d.continue_editing = restore;
    try d.submit(c, "open", try j.obj(c.alloc(), .{ .environment = j.string(name) }));
}

pub fn factory(d: *Desk, c: *ui.Context) !void {
    _ = try d.library.installFactory(d.session(), c.alloc());
    d.zoneTo(.plugins);
    c.changed = true;
    d.studio.notify(d);
}

pub fn draw(d: *Desk, c: *ui.Context) !void {
    const ink = T.palette(c);
    const a = c.alloc();
    var detail: ?S = null;
    const data = try d.session().call(a, "env.list", j.empty, &detail);
    const spaces = try j.list(try j.field(data, "spaces"));
    const envs = try j.list(try j.field(data, "environments"));
    const root = ui.div(c).sizeFull().row();
    defer root.end();
    const compact = c.size.w < 900;
    const rail_width: f32 = if (compact) 212 else 282;
    {
        const rail = T.surface(ui.div(c).hFull().w(rail_width), .panel, 1, null);
        defer rail.end();
        _ = rail.content.p(20).gap(16);
        ui.text(c, "当前会话", ink.title);
        if (button(c, "＋  空白空间", .{ .width = rail_width - 42 })) {
            const v = try d.call(a, "blank", .{});
            return d.enter(try j.str(v, "space"), 0);
        }
        ctl.divider(c);
        ui.text(c, "已打开的空间", ink.detail);
        const list = ui.div(c).grow().wFull().scrollY().gap(5);
        if (spaces.len == 0) ui.text(c, "还没有打开的空间", ink.body);
        for (spaces) |s| {
            const name = try j.str(s, "environment");
            const key = try j.str(s, "space");
            ui.key(c, key);
            if (ctl.row(c, envLabel(name), try a.print("{s}   ·   {s}", .{ key, if (name.len == 0) @as(S, "未保存") else "自动保存" }), eq(d.space, key), null, "rectangle.on.rectangle")) {
                list.end();
                return d.enter(key, 0);
            }
        }
        list.end();
        if (d.space.len != 0) {
            if (button(c, if (d.confirm) "确认关闭此空间" else "关闭空间", .{ .icon = "xmark", .danger = d.confirm })) {
                if (!d.confirm) d.confirm = true else {
                    d.detach();
                    _ = try d.call(a, "close", .{ .space = j.string(d.space) });
                    d.space = "";
                    d.confirm = false;
                }
            }
            if (d.confirm) ui.text(c, "所有窗口将退出此空间，临时内容会丢失。", T.tint(ink.detail, ink.selected));
        }
        ui.text(c, try a.print("已安装 {d} 个插件   ·   {s}", .{ d.session().modules.packages.count(), host.version.version }), ink.detail);
    }
    const body = ui.div(c).grow().hFull().p(if (compact) 16 else 32).gap(16).scrollY();
    defer body.end();
    {
        const heading = ui.div(c).wFull().gap(7);
        defer heading.end();
        ui.text(c, "创作环境", .{ .size = 25, .weight = .semibold, .color = ink.text });
        var caption = ink.body;
        caption.wrap = true;
        caption.truncate = .none;
        ui.text(c, "每个环境有自己的合成、素材和编号，互不影响，改动会自动保存。只想随手试试，用左侧的空白空间。", caption);
    }
    {
        const actions = T.surface(ui.div(c).wFull().h(68), .panel, 10, null);
        defer actions.end();
        _ = actions.content.row().px(16).gap(10).itemsCenter();
        const name = ctl.field(c, &d.env_name, "新环境名称", "folder.badge.plus", null);
        if (button(c, "新建并打开", .{ .primary = true, .icon = "plus" }) or name.submitted) {
            const label = try a.dupe(u8, d.env_name.text());
            _ = try d.call(a, "env.create", .{ .environment = j.string(label) });
            d.env_name.clear();
            return open(d, c, label);
        }
        if (button(c, "导入环境…", .{ .icon = "square.and.arrow.down" })) {
            return d.dialog.open(.import_env, "", .{ .title = "选择环境文件夹，或带插件的交接文件夹", .files = false, .directories = true });
        }
    }
    ctl.divider(c);
    const ready = if (host.services.provider(&d.session().modules, a, "gui", null)) |_| true else |_| false;
    if (!ready) {
        // A codec or an MCP provider cannot create an editing window.
        const card = T.surface(ui.div(c).wFull().h(74), .panel, 10, null);
        defer card.end();
        _ = card.content.row().px(16).gap(14).itemsCenter();
        ctl.tile(c, "shippingbox", 40, true);
        const words = ui.div(c).grow().gap(5).clip();
        ui.text(c, "先装上插件", ink.number);
        ui.text(c, "编辑窗口需要 GUI 插件，可从仓库或本地安装。", ink.detail);
        words.end();
        if (button(c, "管理插件", .{ .target = ctl.target("studio", "getGui") })) return d.zoneTo(.plugins);
        if (button(c, "安装出厂插件", .{ .primary = true, .icon = "arrow.down.circle", .target = ctl.target("studio", "installFactory") })) return factory(d, c);
    }
    if (envs.len == 0) {
        const empty = ui.div(c).wFull().h(222).center().gap(14);
        defer empty.end();
        ctl.tile(c, "folder", 56, false);
        ui.text(c, "这里还没有环境", ink.title);
        ui.text(c, "一个环境放一部作品的全部合成和素材。上面起个名字就能开始。", ink.body);
    } else {
        ui.text(c, try a.print("本机环境   {d}", .{envs.len}), ink.detail);
        for (try d.known.sorted(a, d.session(), envs)) |entry| {
            const name = entry.name;
            ui.key(c, name);
            const line_box = T.surface(ui.div(c).wFull().h(60), .panel, 9, null);
            defer line_box.end();
            _ = line_box.content.row().itemsCenter().pr(14).gap(12);
            // The name is the large target. Other actions stay separate
            // controls, for scripts and for assistive tools as well.
            const lead = ui.div(c).grow().hFull().row().itemsCenter().pl(14).gap(12).rounded(8).clip().control();
            const it = c.interact(lead.index, .{ .focusable = true });
            T.row(lead, it, false);
            ui.access.describe(c, lead.index, .{ .role = .row, .label = try a.print("打开环境 {s}", .{name}), .target = .{ .id = try a.print("environment/{s}", .{name}), .scope = "home", .action = "openEnvironment" } });
            ctl.tile(c, "folder", 34, false);
            const title = ui.div(c).grow().gap(5).clip().tooltip(name, .{});
            ui.text(c, name, ink.number);
            var opened = false;
            for (spaces) |s| if (eq(try j.str(s, "environment"), name)) {
                opened = true;
            };
            const stamp = recent.when(a, d.session().io, entry.seconds);
            ui.text(c, if (opened) try a.print("已打开   ·   {s}", .{stamp}) else stamp, T.tint(ink.detail, if (opened) ink.accent else ink.quiet));
            title.end();
            lead.end();
            if (button(c, "导出…", .{ .icon = "square.and.arrow.up" })) {
                try d.dialog.save(.export_env, .{ .title = "导出到新文件夹", .name = name });
                continue;
            }
            if (button(c, "继续编辑", .{ .target = .{ .id = c.print("resume/{s}", .{name}), .scope = "home", .action = "resume" } })) return openEnvironment(d, c, name, true);
            if (button(c, "打开", .{ .primary = true, .icon = "arrow.up.right" }) or it.clicked) return open(d, c, name);
        }
    }
}
