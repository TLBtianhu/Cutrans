//! One window's working selection. All changes, including file transfers,
//! pass through Session just as they do for MCP clients.
const std = @import("std");
const host = @import("session");
const j = host.j;
const nui = @import("nanoui");
const ui = nui.ui;
const ctl = @import("../controls.zig");
const Lane = @import("../observation.zig").Lane;
const theme = @import("inspector").theme;
const S = j.S;
const V = j.V;
const Arena = std.heap.ArenaAllocator;
const backing = std.heap.page_allocator;
const Tab = enum { groups, media, copy, save };
const tabs = [_]S{ "分组", "素材", "跨环境复制", "另存与导出" };
const Source = struct {
    title: S,
    space: S,
    environment: S,

    fn matches(self: Source, args: V) bool {
        return j.eq(self.space, j.str(args, "from") catch return false) and
            j.eq(self.environment, j.str(args, "environment") catch return false);
    }
};
const Root = struct { title: S, id: i64 };

pub const Organize = struct {
    dialogs: ?*@import("../dialogs.zig").Dialogs = null,
    from_sheet: bool = false,
    tab: Tab = .groups,
    bound: ui.TextBuffer = .{},
    group: ui.TextBuffer = .{},
    import_path: ui.TextBuffer = .{},
    media_path: ui.TextBuffer = .{},
    export_path: ui.TextBuffer = .{},
    new_name: ui.TextBuffer = .{},
    /// A hand-over that opens elsewhere without a hunt for plugins.
    include: bool = true,
    asset_id: i64 = 0,
    confirm_delete: ?i64 = null,
    catalog: Arena = .init(backing),
    sources: ?[]const Source = null,
    source: ?usize = null,
    reading: Lane = .{},
    copying: Lane = .{},
    follow_copy: bool = false,
    content: Arena = .init(backing),
    roots: []const Root = &.{},
    revision: i64 = 0,
    stamp: S = "",
    chosen: std.AutoArrayHashMapUnmanaged(i64, void) = .empty,
    message: @import("../diagnostic.zig").Notice = .{},
    failed: bool = false,

    pub fn deinit(self: *Organize) void {
        self.reading.cancel();
        self.copying.cancel();
        self.bound.deinit();
        self.group.deinit();
        self.import_path.deinit();
        self.media_path.deinit();
        self.export_path.deinit();
        self.new_name.deinit();
        self.message.deinit();
        self.catalog.deinit();
        self.content.deinit();
        self.chosen.deinit(backing);
    }

    fn clearSource(self: *Organize) void {
        self.reading.cancel();
        self.follow_copy = false;
        self.source = null;
        self.chosen.clearRetainingCapacity();
        self.roots = &.{};
        self.stamp = "";
    }

    /// Leaving a view drops its read intent. A submitted copy belongs to
    /// the destination space, but may no longer navigate this window.
    pub fn pause(self: *Organize) void {
        self.clearSource();
        self.sources = null;
        if (self.tab == .copy) self.message.clear();
    }

    pub fn pollCopy(self: *Organize, c: *ui.Context, space: S) !?i64 {
        const done = self.copying.poll(c) orelse return null;
        defer done.release();
        defer self.follow_copy = false;
        c.changed = true;
        if (!self.follow_copy or !j.eq(self.bound.text(), space) or !j.eq(try j.str(done.args, "space"), space)) return null;
        const value = done.result catch |err| {
            if (err == error.StaleInput or err == error.StaleRevision or err == error.MissingSpace) {
                self.clearSource();
                self.message.set("复制前的内容已改变。请刷新来源，重新勾选合成。");
            } else self.message.failure(c.alloc(), err, done.detail orelse "");
            self.failed = true;
            return null;
        };
        self.chosen.clearRetainingCapacity();
        const ids = try j.list(try j.field(value, "ids"));
        return if (ids.len != 0) try j.id(ids[0]) else error.EmptyRoots;
    }

    pub fn show(self: *Organize, c: *ui.Context, session: *host.Session, space: S, active_id: i64) !?i64 {
        const ink = theme.palette(c);
        if (!j.eq(self.bound.text(), space)) {
            const copying = self.copying;
            self.copying = .{};
            self.deinit();
            self.* = .{ .dialogs = self.dialogs, .copying = copying };
            self.bound.set(space);
        }
        const page = ui.div(c).sizeFull().p(14).gap(10).clip();
        defer page.end();
        var f = Frame{ .c = c, .a = c.alloc(), .s = self, .session = session, .space = space, .active = active_id };
        f.state = try f.call("state", .{ .space = j.string(space) });
        f.rev = try j.field(f.state, "revision");
        if (self.tab == .media) {
            c.acceptDrop(page.index);
            if (c.dropAt(page.index)) |drop| if (drop.urls.len != 0) {
                f.dropped = try @import("inspector").filePath(c.alloc(), drop.urls[0]);
            };
        }
        {
            const bar = ui.div(c).row().wFull().h(32).itemsCenter().gap(6);
            defer bar.end();
            for (tabs, 0..) |title, i| {
                const key: Tab = @fromBackingInt(@intCast(i));
                const icon: S = switch (key) {
                    .groups => "folder",
                    .media => "paperclip",
                    .copy => "doc.on.doc",
                    .save => "square.and.arrow.up",
                };
                if (ctl.button(c, title, .{ .icon = icon, .selected = self.tab == key, .tab = true }) and key != self.tab) {
                    self.pause();
                    self.tab = key;
                    self.message.clear();
                    self.confirm_delete = null;
                }
            }
            ui.spacer(c);
            ui.textf(c, ink.detail, "{d} 份合成   ·   {d} 份素材", .{
                (try j.field(f.state, "comps")).object.count(), (try j.field(f.state, "assets")).object.count(),
            });
        }
        ctl.divider(c);
        var jump: ?i64 = null;
        {
            ui.key(c, @tagName(self.tab));
            const body = ui.div(c).wFull().grow().gap(10).clip();
            defer body.end();
            f.draw() catch |err| {
                self.message.failure(f.a, err, f.detail orelse session.modules.diagnostic);
                self.failed = true;
                c.changed = true;
            };
            jump = f.jump;
        }
        const failed = self.failed and self.message.text().len != 0;
        const status = ui.div(c).row().wFull().h(if (failed) 32 else 23).itemsCenter().gap(8).clip();
        defer status.end();
        const text = if (self.message.text().len > 0) self.message.text() else switch (self.tab) {
            .groups => "输入或选择组名，勾选合成与素材。移出分组会保留原件。",
            .media => "导入的是文件的副本，原文件不会被改动。",
            .copy => "勾选要复制的合成。相关上游和素材随合成一起复制，可一步撤销。",
            .save => "另存与导出均保留当前空间。后续编辑不会写入副本。",
        };
        const color = if (self.message.text().len == 0) ink.quiet else if (self.failed) ink.error_text else ink.accent;
        ui.icon(c, "info.circle", .{ .size = 12, .color = color });
        if (failed) {
            self.message.show(c, "organize", text, null);
            return jump;
        }
        _ = status.tooltip(text, .{});
        ui.text(c, text, theme.tint(ink.detail, color));
        return jump;
    }
};

fn button(c: *ui.Context, label: S, width: f32, primary: bool, enabled: bool) bool {
    return ctl.button(c, label, .{ .width = width, .primary = primary, .enabled = enabled });
}

fn input(c: *ui.Context, buffer: *ui.TextBuffer, prompt: S) void {
    _ = ctl.field(c, buffer, prompt, "", null);
}

fn item(c: *ui.Context, label: S, icon: S, suffix: S, on: bool, enabled: bool) bool {
    const ink = theme.palette(c);
    const row = ui.div(c).row().grow().h(34).itemsCenter().gap(8).px(9).rounded(5).clip();
    defer row.end();
    const it = if (enabled) c.interact(row.index, .{ .focusable = true }) else null;
    c.addA11y(row.index, .row, label, suffix, on, enabled);
    _ = row.tooltip(label, .{});
    theme.row(row, it, on);
    ui.icon(c, icon, .{ .size = 13, .color = if (on) ink.accent else ink.quiet });
    const title = ui.div(c).grow().clip();
    ui.text(c, label, theme.tint(ink.body, if (on) ink.active_text else ink.sub));
    title.end();
    if (suffix.len != 0) ui.text(c, suffix, ink.detail);
    if (it != null and it.?.clicked) {
        c.changed = true;
        return true;
    }
    return false;
}

fn pane(d: ui.Div) theme.Surface {
    const surface = theme.surface(d.hFull(), .panel, 9, null);
    _ = surface.content.p(11).gap(9).clip();
    return surface;
}

fn rowBox(c: *ui.Context) ui.Div {
    return ui.div(c).row().wFull().h(34).itemsCenter().gap(7);
}

fn list(c: *ui.Context, n: usize, empty: S) ui.ListRows {
    const ink = theme.palette(c);
    if (n == 0) ui.text(c, empty, ink.detail);
    return ui.list(c, .{ .count = n, .row_height = 34, .gap = 3, .padding = .all(2) });
}

const Frame = struct {
    s: *Organize,
    c: *ui.Context,
    a: j.A,
    session: *host.Session,
    space: S,
    active: i64,
    state: V = .null,
    rev: V = .null,
    detail: ?S = null,
    jump: ?i64 = null,
    dropped: ?S = null,

    fn call(f: *Frame, op: S, args: anytype) !V {
        return f.session.call(f.a, op, try j.obj(f.a, args), &f.detail);
    }

    fn note(f: *Frame, comptime fmt: S, args: anytype) void {
        f.s.message.set(f.a.print(fmt, args) catch "操作未完成");
        f.s.failed = false;
        f.c.changed = true;
    }

    fn draw(f: *Frame) !void {
        switch (f.s.tab) {
            .groups => try f.groups(),
            .media => try f.media(),
            .copy => try f.copy(),
            .save => try f.save(),
        }
    }

    fn changeGroup(f: *Frame, name: S, ids: []const V, toggle: ?i64) !void {
        var next = try std.json.Array.initCapacity(f.a, ids.len + 1);
        if (toggle) |id| {
            for (ids) |v| if (try j.id(v) != id) {
                next.appendAssumeCapacity(v);
            };
            if (next.items.len == ids.len) next.appendAssumeCapacity(j.int(id));
        }
        _ = try f.call("folder.set", .{ .space = j.string(f.space), .revision = f.rev, .name = j.string(name), .ids = V{ .array = next } });
        if (next.items.len == 0) {
            f.note("已移除分组「{s}」，合成和素材均保留", .{name});
            f.s.group.clear();
        } else f.note("「{s}」现有 {d} 项", .{ name, next.items.len });
    }

    fn groups(f: *Frame) !void {
        const ink = theme.palette(f.c);
        const c = f.c;
        const s = f.s;
        const folders = (try j.field(f.state, "folders")).object;
        const comps = (try j.field(f.state, "comps")).object;
        const media_items = (try j.field(f.state, "assets")).object;
        const split = ui.div(c).row().sizeFull().gap(14);
        defer split.end();
        {
            const side = pane(ui.div(c).w(220));
            defer side.end();
            const header = rowBox(c);
            ui.textf(c, ink.number, "分组  {d}", .{folders.count()});
            ui.spacer(c);
            if (ctl.button(c, "新分组", .{ .icon = "plus" })) {
                s.group.clear();
                s.group.focus();
                s.message.clear();
            }
            header.end();
            var rows = list(c, folders.count(), "还没有分组");
            defer rows.end();
            while (rows.next()) |i| {
                const name = folders.keys()[i];
                ui.key(c, name);
                const box = rowBox(c);
                defer box.end();
                const count = (try j.list(folders.values()[i])).len;
                if (item(c, name, "folder", try f.a.print("{d}", .{count}), j.eq(s.group.text(), name), true)) {
                    s.group.set(name);
                    s.message.clear();
                }
            }
        }
        const right = pane(ui.div(c).grow());
        defer right.end();
        const controls = rowBox(c);
        input(c, &s.group, "输入组名，再勾选下方内容");
        const name = s.group.text();
        const active = folders.get(name);
        const remove = ctl.button(c, "移除分组", .{ .icon = "minus.circle", .danger = true, .enabled = active != null });
        controls.end();
        const ids = if (active) |v| try j.list(v) else &[_]V{};
        if (remove) return f.changeGroup(name, ids, null);
        var members: std.AutoHashMapUnmanaged(i64, void) = .empty;
        for (ids) |v| try members.put(f.a, try j.id(v), {});
        var rows = list(c, comps.count() + media_items.count(), "创建合成或导入素材后，即可加入分组");
        defer rows.end();
        while (rows.next()) |i| {
            const comp = i < comps.count();
            const entry = if (comp) comps.values()[i] else media_items.values()[i - comps.count()];
            const id = try j.id(try j.field(entry, "id"));
            ui.keyInt(c, @intCast(id));
            const row = rowBox(c);
            defer row.end();
            const selected = members.contains(id);
            const title = try j.str(entry, "title");
            const kind: S = if (!comp) "素材" else if (f.active == id) "当前合成" else "合成";
            if (item(c, title, if (selected) "checkmark.square.fill" else "square", try f.a.print("{s}  #{d}", .{ kind, id }), selected, true)) {
                if (name.len == 0) {
                    s.group.focus();
                    f.note("先输入组名，再选择要加入的项目", .{});
                } else return f.changeGroup(name, ids, id);
            }
            if (comp) {
                if (theme.iconButton(c, "arrow.up.right", "打开合成", true)) f.jump = id;
            } else if (theme.iconButton(c, "paperclip", "查看素材", true)) {
                s.asset_id = id;
                s.media_path.clear();
                s.tab = .media;
                s.message.clear();
                c.changed = true;
            }
        }
    }

    fn media(f: *Frame) !void {
        const ink = theme.palette(f.c);
        const s = f.s;
        const c = f.c;
        const items = (try j.field(f.state, "assets")).object;
        {
            const bar = rowBox(c);
            defer bar.end();
            input(c, &s.import_path, "素材文件的绝对路径，也可以把文件拖进来");
            var chosen: ?S = null;
            if (s.from_sheet) {
                s.from_sheet = false;
                chosen = s.import_path.text();
            }
            if (button(c, "导入路径", 78, false, s.import_path.text().len > 0)) chosen = s.import_path.text();
            if (ctl.button(c, "导入文件…", .{ .primary = true, .icon = "square.and.arrow.down" })) {
                try s.dialogs.?.open(.import_asset, "", .{ .title = "选择要导入的素材", .button = "导入" });
            }
            if (f.dropped) |path| chosen = path;
            if (chosen) |path| {
                const result = try f.call("asset.import", .{
                    .space = j.string(f.space),
                    .revision = f.rev,
                    .path = j.string(path),
                });
                s.asset_id = try j.id(try j.field(result, "id"));
                s.confirm_delete = null;
                s.import_path.clear();
                s.media_path.clear();
                f.note("已导入素材 #{d}，在合成的素材字段里就能选到", .{s.asset_id});
                return;
            }
        }
        if (items.count() == 0) {
            const empty = ui.div(c).grow().wFull().center().gap(10);
            defer empty.end();
            ctl.tile(c, "paperclip", 48, false);
            ui.text(c, "导入的文件会随环境一起保存", ink.body);
            return;
        }
        const split = ui.div(c).row().wFull().grow().gap(14).clip();
        defer split.end();
        {
            const side = pane(ui.div(c).w(240));
            defer side.end();
            var rows = list(c, items.count(), "");
            defer rows.end();
            while (rows.next()) |i| {
                const entry = items.values()[i];
                const id = try j.id(try j.field(entry, "id"));
                ui.keyInt(c, @intCast(id));
                const box = rowBox(c);
                defer box.end();
                if (item(c, try j.str(entry, "title"), "doc", try f.a.print("#{d}", .{id}), s.asset_id == id, true)) {
                    s.asset_id = id;
                    s.confirm_delete = null;
                    s.media_path.clear();
                    s.message.clear();
                }
            }
        }
        const card = theme.surface(ui.div(c).grow().hFull().clip(), .panel, 8, null);
        defer card.end();
        _ = card.content.p(16).gap(12).scrollY();
        const entry = items.get(try j.key(f.a, s.asset_id)) orelse {
            ui.text(c, "选择左侧素材查看详情", ink.body);
            return;
        };
        ui.text(c, try j.str(entry, "title"), ink.title);
        ui.textf(c, ink.detail, "素材 #{d}    ·    {d} 字节", .{ s.asset_id, (try j.field(entry, "size")).integer });
        const digest = try j.str(entry, "sha");
        const hash = ui.div(c).wFull().clip().tooltip(digest, .{});
        ui.textf(c, ink.detail, "SHA-256   {s}", .{digest});
        hash.end();
        ctl.divider(c);
        {
            const row = rowBox(c);
            defer row.end();
            input(c, &s.media_path, "导出文件的绝对路径");
            if (button(c, "另存至…", 80, false, true)) {
                const filename = std.fs.path.basename(try j.str(entry, "title"));
                try s.dialogs.?.save(.export_asset, .{ .title = "导出原始素材", .name = filename });
            }
        }
        const actions = rowBox(c);
        defer actions.end();
        if (button(c, "导出原件", 88, true, s.media_path.text().len > 0)) {
            _ = try f.call("asset.export", .{ .space = j.string(f.space), .id = j.int(s.asset_id), .path = j.string(s.media_path.text()) });
            f.note("已导出至 {s}", .{s.media_path.text()});
        }
        ui.spacer(c);
        const armed = s.confirm_delete == s.asset_id;
        if (armed and button(c, "取消", 58, false, true)) s.confirm_delete = null;
        if (ctl.button(c, if (armed) "确认删除" else "删除素材", .{ .icon = "trash", .danger = true })) {
            if (!armed) {
                s.confirm_delete = s.asset_id;
            } else {
                s.confirm_delete = null;
                _ = try f.call("asset.delete", .{ .space = j.string(f.space), .id = j.int(s.asset_id), .revision = f.rev });
                f.note("已删除素材 #{d}，可撤销", .{s.asset_id});
                s.asset_id = 0;
                s.media_path.clear();
            }
        }
    }

    fn save(f: *Frame) !void {
        const ink = theme.palette(f.c);
        const s = f.s;
        const c = f.c;
        const name = try j.str(f.state, "environment");
        const column = ui.div(c).sizeFull().gap(12).scrollY();
        defer column.end();
        {
            const card = theme.surface(ui.div(c).wFull().h(135), .panel, 8, null);
            defer card.end();
            _ = card.content.p(16).gap(10);
            ui.text(c, "另存到首页", ink.title);
            ui.text(c, if (name.len == 0) "关闭空白空间前请保留副本。继续编辑副本时，从首页打开它。" else "用当前内容新建一个环境，两边之后互不影响。", ink.detail);
            const row = rowBox(c);
            defer row.end();
            input(c, &s.new_name, "新环境名称");
            if (button(c, "另存环境", 96, true, s.new_name.text().len > 0)) {
                _ = try f.call("env.save", .{ .space = j.string(f.space), .environment = j.string(s.new_name.text()) });
                f.note("已在首页新建「{s}」，当前空间保持不变", .{s.new_name.text()});
                s.new_name.clear();
            }
        }
        {
            const card = theme.surface(ui.div(c).wFull().h(175), .panel, 8, null);
            defer card.end();
            _ = card.content.p(16).gap(10);
            ui.text(c, "导出给别人", ink.title);
            const line = rowBox(c);
            input(c, &s.export_path, "要创建的新目录的绝对路径");
            const choose = button(c, "选择位置…", 96, false, true);
            line.end();
            if (choose) {
                try s.dialogs.?.save(.save_as, .{
                    .title = "创建新的交接目录",
                    .name = if (name.len == 0) "作品副本" else try f.a.print("{s}副本", .{name}),
                });
            }
            const row = rowBox(c);
            if (item(c, "附带所需插件", if (s.include) "checkmark.square.fill" else "square", "", s.include, true)) s.include = !s.include;
            const export_now = button(c, "导出环境", 96, true, s.export_path.text().len != 0);
            row.end();
            if (export_now) {
                _ = try f.call("env.export", .{
                    .space = j.string(f.space),
                    .path = j.string(s.export_path.text()),
                    .includePackages = V{ .bool = s.include },
                });
                f.note("已导出至 {s}", .{s.export_path.text()});
            }
            ui.text(c, if (s.include) "连同用到的插件一起导出，对方打开就能用。需要同类系统的电脑。" else "包含全部合成和素材。对方要自己装好同样版本的插件。", ink.detail);
        }
    }

    fn refresh(f: *Frame) !void {
        f.s.pause();
        try f.s.reading.submit(f.session, "env.list", j.empty, false);
        f.c.animationFrame();
    }

    fn sources(f: *Frame, home: V) !void {
        const s = f.s;
        _ = s.catalog.reset(.retain_capacity);
        const a = s.catalog.allocator();
        var result: std.ArrayList(Source) = .empty;
        var open: std.StringHashMapUnmanaged(S) = .empty;
        for (try j.list(try j.field(home, "spaces"))) |space| {
            const name = try j.str(space, "environment");
            const key = try j.str(space, "space");
            if (name.len != 0) {
                try open.put(f.a, name, key);
            } else if (!j.eq(key, f.space)) {
                try result.append(a, .{
                    .title = try a.print("空白空间 · {s}", .{key}),
                    .space = try a.dupe(u8, key),
                    .environment = "",
                });
            }
        }
        const current = try j.str(f.state, "environment");
        for (try j.list(try j.field(home, "environments"))) |env| {
            const name = try j.text(env);
            if (j.eq(current, name)) continue;
            const owned = try a.dupe(u8, name);
            try result.append(a, .{
                .title = owned,
                .space = try a.dupe(u8, open.get(name) orelse ""),
                .environment = owned,
            });
        }
        s.sources = result.items;
    }

    // A name describes a closed environment, a space key a live one. Never
    // open or close a shared space merely to populate this chooser.
    fn source(f: *Frame, index: usize, commit: bool) !void {
        const s = f.s;
        const selected = s.sources.?[index];
        var args = try j.obj(f.a, .{
            .space = j.string(f.space),
            .from = j.string(selected.space),
            .environment = j.string(selected.environment),
        });
        if (commit) {
            var roots = try std.json.Array.initCapacity(f.a, s.chosen.count());
            for (s.chosen.keys()) |id| roots.appendAssumeCapacity(j.int(id));
            try args.object.put(f.a, "roots", .{ .array = roots });
            try args.object.put(f.a, "revision", f.rev);
            try args.object.put(f.a, "sourceRevision", j.int(s.revision));
            try args.object.put(f.a, "sourceStamp", j.string(s.stamp));
            try s.copying.submit(f.session, "organize.copy", args, false);
            s.follow_copy = true;
        } else {
            s.clearSource();
            try s.reading.submit(f.session, "organize.source", args, false);
            s.source = index;
        }
        s.message.clear();
        f.c.animationFrame();
    }

    fn collect(f: *Frame) !void {
        const s = f.s;
        const done = s.reading.poll(f.c) orelse return;
        defer done.release();
        f.c.changed = true;
        // Keep an empty list on failure. Only the refresh button retries.
        if (s.sources == null) s.sources = &.{};
        const result = done.result catch |err| {
            s.source = null;
            f.detail = try f.a.dupe(u8, done.detail orelse "");
            return err;
        };
        if (j.eq(done.op, "env.list")) return f.sources(result);
        const index = s.source orelse return;
        const selected = s.sources.?[index];
        if (!j.eq(try j.str(done.args, "space"), f.space) or !selected.matches(done.args)) return;
        const comps = (try j.field(result, "comps")).object;
        _ = s.content.reset(.retain_capacity);
        const a = s.content.allocator();
        const choices = try a.alloc(Root, comps.count());
        for (choices, comps.values()) |*choice, comp| choice.* = .{
            .id = try j.id(try j.field(comp, "id")),
            .title = try a.dupe(u8, try j.str(comp, "title")),
        };
        s.revision = (try j.field(result, "revision")).integer;
        s.stamp = try a.dupe(u8, try j.str(result, "sourceStamp"));
        s.roots = choices;
    }

    fn copy(f: *Frame) !void {
        const ink = theme.palette(f.c);
        const s = f.s;
        const c = f.c;
        try f.collect();
        const split = ui.div(c).row().sizeFull().gap(14);
        defer split.end();
        {
            const left = pane(ui.div(c).w(240));
            defer left.end();
            const header = rowBox(c);
            ui.text(c, "复制来源", ink.number);
            ui.spacer(c);
            const refresh_now = ctl.button(c, "刷新", .{ .icon = "arrow.clockwise" });
            header.end();
            if (refresh_now or (s.sources == null and s.reading.task == null)) try f.refresh();
            var rows = list(c, if (s.sources) |items| items.len else 0, if (s.sources == null) "正在读取环境…" else "暂无其他环境或空间");
            defer rows.end();
            while (rows.next()) |i| {
                const src = s.sources.?[i];
                ui.key(c, if (src.space.len != 0) c.print("space/{s}", .{src.space}) else c.print("environment/{s}", .{src.environment}));
                const box = rowBox(c);
                defer box.end();
                if (item(c, src.title, "square.stack.3d.up", if (src.space.len == 0) "" else "已打开", s.source == i, true))
                    try f.source(i, false);
            }
        }
        const right = pane(ui.div(c).grow());
        defer right.end();
        const index = s.source orelse {
            _ = right.content.center();
            ctl.tile(c, "doc.on.doc", 48, false);
            ui.text(c, "从左侧选择来源，查看可复制的合成", ink.body);
            return;
        };
        if (s.reading.task != null) {
            _ = right.content.center();
            ui.text(c, "正在读取合成…", ink.body);
            return;
        }
        const busy = s.copying.task != null;
        const bar = rowBox(c);
        ui.textf(c, ink.body, "已选 {d} / {d}", .{ s.chosen.count(), s.roots.len });
        if (busy) ui.text(c, "正在复制…", ink.detail);
        ui.spacer(c);
        const copy_now = button(c, "复制所选合成", 114, true, !busy and s.chosen.count() > 0);
        bar.end();
        if (copy_now) return f.source(index, true);
        ui.key(c, s.stamp);
        var rows = list(c, s.roots.len, "此环境还没有合成");
        defer rows.end();
        while (rows.next()) |i| {
            const entry = s.roots[i];
            ui.keyInt(c, @intCast(entry.id));
            const box = rowBox(c);
            defer box.end();
            const on = s.chosen.contains(entry.id);
            if (item(c, entry.title, if (on) "checkmark.square.fill" else "square", try f.a.print("#{d}", .{entry.id}), on, !s.follow_copy)) {
                if (!s.chosen.orderedRemove(entry.id)) try s.chosen.put(backing, entry.id, {});
            }
        }
    }
};
