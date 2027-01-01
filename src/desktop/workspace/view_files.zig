//! Personal view files live outside the environment. This sheet is a client
//! of the same operations as MCP. Only its inputs and chooser rows live here.
const std = @import("std");
const ui = @import("nanoui").ui;
const T = @import("inspector").theme;
const host = @import("session");
const j = host.j;
const S = j.S;
const ctl = @import("../controls.zig");
const errors = @import("../errors.zig");
const Address = @import("desk_views.zig").Address;

pub const Scope = struct {
    session: *host.Session,
    space: S,
    key: Address,
    id: i64,

    fn args(self: Scope, a: j.A) !j.V {
        return self.key.args(a, self.space);
    }

    fn destination(self: Scope, a: j.A, name: S) !j.V {
        if (name.len != 0) return (Address{ .observer = self.key.observer, .view_id = name }).args(a, self.space);
        var index: usize = 1;
        while (true) : (index += 1) {
            const id = try a.print("view-{d}", .{index});
            if (self.session.views.generation(self.space, self.key.observer, id) == null)
                return (Address{ .observer = self.key.observer, .view_id = id }).args(a, self.space);
        }
    }
};

pub fn warnings(a: j.A, record: j.V) !S {
    const values = try j.list(j.get(record, "warnings") orelse return "");
    if (values.len == 0) return "";
    const lines = try a.alloc(S, values.len);
    for (lines, values) |*text, item| {
        const code = try j.str(item, "code");
        const subject = try j.str(item, "subject");
        const path = try j.str(item, "path");
        const where = if (j.get(item, "entry")) |entry|
            try a.print("现场 {s} · {s}", .{ try j.text(entry), path })
        else
            path;
        const saved: S = if ((try j.field(item, "preserved")).bool) " · 已保留原文" else "";
        text.* = if (j.eq(code, "FileNotFound"))
            try a.print("找不到 {s}.view", .{subject})
        else if (j.eq(code, "DuplicateViewUid"))
            try a.print("多份文件与 {s}.view 使用同一标识，请核对副本", .{subject})
        else if (j.eq(code, "ViewUidMismatch"))
            try a.print("{s}.view 的标识已改变，未续写同名文件", .{subject})
        else if (where.len == 0)
            try a.print("{s}.view · {s}", .{ subject, code })
        else
            try a.print("{s} · {s} · {s}{s}", .{ where, subject, code, saved });
    }
    return a.print("视图恢复提示 · {s}", .{try std.mem.join(a, "　/　", lines)});
}

pub const Change = struct { key: ?Address = null, warning: S = "" };
const Item = struct { key: Address, file: S, selected: bool };

/// A binding uses the whole stable route, never the row index, hit position
/// or just the final path component. Keep only those keys while the sheet is open.
const Entries = struct {
    list: j.V = j.empty,
    route: j.V = j.empty,

    fn binding(self: Entries, target: i64, via: bool) !S {
        for (try j.list(try j.field(self.list, "bindings"))) |item| {
            if (try j.number(try j.field(item, "target")) != target) continue;
            if (j.get(item, "via")) |path| {
                if (!via or !host.merge.equal(path, self.route)) continue;
            } else if (via) continue;
            return j.str(item, "entry");
        }
        return "";
    }

    fn routeLabel(self: Entries, a: j.A, id: i64) !S {
        const route = try j.list(self.route);
        if (route.len == 0) return "从引用进入合成后，可以为这条路径单独绑定现场。";
        const steps = try a.alloc(S, route.len + 1);
        for (route, steps[0..route.len]) |step, *out| {
            out.* = try a.print("#{d} {s}", .{ try j.number(try j.field(step, "target")), try j.str(step, "path") });
        }
        steps[route.len] = try a.print("#{d}", .{id});
        return std.mem.join(a, " → ", steps);
    }
};

fn entryAction(c: *ui.Context, comptime id: S, name: S, text: S, enabled: bool, selected: bool) bool {
    return ctl.button(c, text, .{
        .identity = id,
        .enabled = enabled,
        .selected = selected,
        .danger = j.eq(id, "confirmForget"),
        .target = .{ .scope = "viewFiles", .action = id, .id = c.print("viewFiles/{s}/{s}", .{ id, name }) },
    });
}

fn action(c: *ui.Context, comptime id: S, text: S, primary: bool, enabled: bool) bool {
    return ctl.button(c, text, .{ .primary = primary, .enabled = enabled, .target = ctl.target("viewFiles", id) });
}

fn line(c: *ui.Context) ui.Div {
    return ui.div(c).row().itemsCenter().gap(8).h(36).wFull();
}

fn label(c: *ui.Context, text: S, style: ui.TextStyle) void {
    const box = ui.div(c).grow().clip().tooltip(text, .{});
    ui.text(c, text, style);
    box.end();
}

pub const Manager = struct {
    open: bool = false,
    page: enum { current, entries, files, session, text } = .current,
    file: ui.TextBuffer = .{},
    new_id: ui.TextBuffer = .{},
    bound: ui.TextBuffer = .{},
    message: ui.TextBuffer = .{},
    failed: bool = false,
    cache: std.heap.ArenaAllocator = .init(std.heap.page_allocator),
    names: []const j.V = &.{},
    items: []Item = &.{},
    entries: Entries = .{},
    new_entry: ui.TextBuffer = .{},
    removing: S = "",
    text_entry: S = "",
    text_target: i64 = 0,
    input: ui.TextBuffer = .{},
    original: S = "",
    token: S = "",
    dirty: bool = false,
    generation: usize = 0,

    pub fn deinit(self: *Manager) void {
        self.cache.deinit();
        self.file.deinit();
        self.new_id.deinit();
        self.new_entry.deinit();
        self.bound.deinit();
        self.message.deinit();
        self.input.deinit();
    }

    fn feedback(self: *Manager, text: S, failed: bool) void {
        self.message.set(text);
        self.failed = failed;
    }

    fn call(self: *Manager, scope: Scope, a: j.A, op: S, args: j.V) !j.V {
        var detail: ?S = null;
        return scope.session.call(a, op, args, &detail) catch |err| {
            self.feedback(errors.message(a, err, detail orelse ""), true);
            return error.ViewCommandFailed;
        };
    }

    pub fn show(self: *Manager, c: *ui.Context, scope: Scope) !void {
        self.close(c);
        self.file.clear();
        self.new_id.clear();
        self.new_entry.clear();
        self.bound.clear();
        self.feedback("", false);
        self.open = true;
        const a = c.alloc();
        const record = self.call(scope, a, "view.list", try scope.args(a)) catch return;
        for (try j.list(try j.field(record, "views"))) |view| {
            if (j.get(view, "name")) |name| self.bound.set(try j.text(name));
        }
    }

    pub fn close(self: *Manager, c: *ui.Context) void {
        self.file.retireField(c);
        self.new_id.retireField(c);
        self.new_entry.retireField(c);
        self.input.retireField(c);
        self.dirty = false;
        self.open = false;
        self.page = .current;
        _ = self.cache.reset(.free_all);
        self.items = &.{};
        self.entries = .{};
        self.removing = "";
        self.text_entry = "";
        self.names = &.{};
        self.original = "";
        self.token = "";
        c.changed = true;
    }

    fn create(self: *Manager, scope: Scope, a: j.A, duplicate: bool) !Change {
        const args = try scope.destination(a, self.new_id.text());
        const source = if (duplicate) try self.call(scope, a, "view.read", try scope.args(a)) else null;
        var init = try j.copy(a, args);
        try init.object.put(a, "id", j.int(scope.id));
        _ = try self.call(scope, a, "view.create", init);
        // A new view has its own token. A rejected copy must not leave a
        // blank, attached view under the name chosen by the author.
        errdefer {
            var detail: ?S = null;
            _ = scope.session.call(a, "view.close", args, &detail) catch {};
        }
        if (source) |doc| {
            const dest = try self.call(scope, a, "view.read", args);
            var write = try j.copy(a, args);
            try write.object.put(a, "document", try j.field(doc, "document"));
            try write.object.put(a, "token", try j.field(dest, "token"));
            _ = try self.call(scope, a, "view.write", write);
        }
        return .{ .key = try Address.from(args) };
    }

    fn save(self: *Manager, scope: Scope, a: j.A, template: bool, bind: bool) !void {
        var args = try scope.args(a);
        const name = self.file.text();
        try args.object.put(a, "name", j.string(name));
        try args.object.put(a, "template", .{ .bool = template });
        try args.object.put(a, "autosave", .{ .bool = bind });
        _ = try self.call(scope, a, "view.save", args);
        if (bind) self.bound.set(name);
        self.feedback(if (template) "模板已保存。加载时会套用到当前合成。" else if (bind) "已保存。要从首页恢复，请设置“继续编辑”。" else "已存一份副本，之后的修改不会写入副本。", false);
    }

    fn listFiles(self: *Manager, scope: Scope, a: j.A) !void {
        const reply = try self.call(scope, a, "view.saved", j.empty);
        _ = self.cache.reset(.free_all);
        self.names = try j.list(try j.clone(self.cache.allocator(), try j.field(reply, "names")));
        self.feedback("", false);
        self.page = .files;
    }

    fn load(self: *Manager, scope: Scope, a: j.A, name: S, bind: bool) !Change {
        const saved = try self.call(scope, a, "view.saved", try j.obj(a, .{ .name = j.string(name) }));
        const kind = try j.str(try j.field(saved, "document"), "kind");
        const template = j.eq(kind, "template");
        if (!template and !j.eq(kind, "view")) return error.InvalidViewFile;
        if (template and bind) return error.TemplateIsCopy;
        if (template and scope.id == 0) return error.MissingTarget;
        var args = try scope.destination(a, self.new_id.text());
        try args.object.put(a, "name", j.string(name));
        try args.object.put(a, "autosave", .{ .bool = bind });
        if (template) try args.object.put(a, "id", j.int(scope.id));
        const record = try self.call(scope, a, "view.open", args);
        return .{ .key = try Address.from(args), .warning = try warnings(a, record) };
    }

    fn listViews(self: *Manager, scope: Scope, a: j.A) !void {
        const result = try self.call(scope, a, "view.list", try j.obj(a, .{ .space = j.string(scope.space) }));
        _ = self.cache.reset(.free_all);
        const own = self.cache.allocator();
        var items: std.ArrayList(Item) = .empty;
        for (try j.list(try j.field(result, "views"))) |view| {
            const file = j.str(view, "name") catch continue;
            const key = try Address.from(view);
            const current = scope.key.eql(key);
            try items.append(own, .{
                .key = .{ .observer = try own.dupe(u8, key.observer), .view_id = try own.dupe(u8, key.view_id) },
                .selected = current,
                .file = try own.dupe(u8, file),
            });
            if (current and items.items.len > 1) std.mem.swap(Item, &items.items[0], &items.items[items.items.len - 1]);
        }
        self.items = items.items;
        self.feedback("", false);
        self.page = .session;
    }

    fn remember(self: *Manager, scope: Scope, a: j.A, clear: bool) !void {
        var items = std.json.Array.init(a);
        if (!clear) {
            for (self.items) |item| {
                if (!item.selected) continue;
                // Recheck the binding, including a replacement under the same
                // observer and viewId, before changing the personal startup list.
                const reply = try self.call(scope, a, "view.list", try item.key.args(a, scope.space));
                const rows = try j.list(try j.field(reply, "views"));
                if (rows.len != 1 or !j.eq(j.str(rows[0], "name") catch "", item.file)) return error.StaleView;
                try items.append(try j.obj(a, .{ .observer = j.string(item.key.observer), .viewId = j.string(item.key.view_id) }));
            }
            if (items.items.len == 0) return error.MissingView;
        }
        _ = try self.call(scope, a, "view.remember", try j.obj(a, .{ .space = j.string(scope.space), .items = j.V{ .array = items } }));
        self.feedback(if (clear) "已清除这个环境的继续编辑记录。视图文件仍在本机。" else try a.print("已记住 {d} 份视图。在首页点“继续编辑”即可恢复。", .{items.items.len}), false);
        self.page = .current;
    }

    fn snapshot(self: *Manager, scope: Scope, a: j.A) !Entries {
        const list = try self.call(scope, a, "view.entries", try scope.args(a));
        var args = try scope.args(a);
        try args.object.put(a, "path", j.string("/trail"));
        const reply = try self.call(scope, a, "view.read", args);
        const trail = try j.list(try j.field(reply, "value"));
        var route = try std.json.Array.initCapacity(a, trail.len);
        for (trail) |step| route.appendAssumeCapacity(try j.obj(a, .{
            .target = try j.field(step, "target"),
            .path = try j.field(step, "path"),
            .source = try j.field(step, "source"),
        }));
        return .{ .list = list, .route = .{ .array = route } };
    }

    fn listEntries(self: *Manager, scope: Scope, a: j.A) !void {
        const latest = try self.snapshot(scope, a);
        var cache = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        errdefer cache.deinit();
        self.entries = .{
            .list = try j.clone(cache.allocator(), latest.list),
            .route = try j.clone(cache.allocator(), latest.route),
        };
        self.cache.deinit();
        self.cache = cache;
        self.removing = "";
        self.feedback("", false);
        self.page = .entries;
    }

    fn entryArgs(self: *Manager, scope: Scope, a: j.A, name: S) !j.V {
        // The sheet is a snapshot. Another mount may have navigated through a
        // different reference to the same target while the user was choosing.
        const latest = try self.snapshot(scope, a);
        if (!host.merge.equal(self.entries.list, latest.list) or !host.merge.equal(self.entries.route, latest.route)) {
            self.feedback("现场或引用路径已改变，请刷新后再操作。", true);
            return error.ViewCommandFailed;
        }
        var args = try scope.args(a);
        try args.object.put(a, "entry", j.string(name));
        return args;
    }

    fn bindEntry(self: *Manager, scope: Scope, a: j.A, name: S, via: bool, remove: bool) !void {
        var args = try self.entryArgs(scope, a, name);
        try args.object.put(a, "via", .{ .bool = via });
        try args.object.put(a, "unbind", .{ .bool = remove });
        _ = try self.call(scope, a, "view.bind", args);
        try self.listEntries(scope, a);
        self.feedback(if (remove) "已解除绑定。现场仍可取回。" else if (via) "下次从这条路径进入时，会使用所选现场。" else "直接打开这份合成时，会使用所选现场。", false);
    }

    fn readText(self: *Manager, c: *ui.Context, scope: Scope, entry: ?S) !void {
        const a = c.alloc();
        var args = try scope.args(a);
        if (entry) |name| try args.object.put(a, "entry", j.string(name));
        const reply = try self.call(scope, a, "view.read", args);
        const warning = try warnings(a, reply);
        // Keep both the original token and the user's draft across a conflict.
        // Only a successful explicit reload retires this field's undo stack.
        var cache = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        errdefer cache.deinit();
        const doc = try j.field(reply, "document");
        const id = try j.number(try j.field(doc, "target"));
        const source = try std.json.Stringify.valueAlloc(cache.allocator(), doc, .{ .whitespace = .indent_2 });
        const token = try cache.allocator().dupe(u8, try j.str(reply, "token"));
        const name = try cache.allocator().dupe(u8, try j.str(reply, "entry"));
        if (self.input.replace(0, self.input.text().len, source) != source.len) return error.OutOfMemory;
        self.cache.deinit();
        self.cache = cache;
        self.token = token;
        self.text_entry = name;
        self.text_target = id;
        self.original = source;
        self.input.retireField(c);
        self.input.want_caret = 0;
        self.input.want_selection = null;
        self.generation +%= 1;
        self.dirty = false;
        self.feedback(warning, warning.len != 0);
        self.page = .text;
    }

    fn writeText(self: *Manager, a: j.A, scope: Scope) !Change {
        var scan = std.json.Scanner.initCompleteInput(a, self.input.text());
        defer scan.deinit();
        var where: std.json.Diagnostics = .{};
        scan.enableDiagnostics(&where);
        const doc = std.json.parseFromTokenSourceLeaky(j.V, a, &scan, .{ .duplicate_field_behavior = .@"error" }) catch |err| {
            self.feedback(try a.print("JSON 第 {d} 行，第 {d} 字节 · {s}", .{ where.getLine(), where.getColumn(), errors.describe(err) }), true);
            return error.ViewCommandFailed;
        };
        var args = try scope.args(a);
        try args.object.put(a, "document", doc);
        try args.object.put(a, "token", j.string(self.token));
        try args.object.put(a, "entry", j.string(self.text_entry));
        const result = try self.call(scope, a, "view.write", args);
        return .{ .warning = try warnings(a, result) };
    }

    pub fn draw(self: *Manager, c: *ui.Context, scope: Scope) ?Change {
        const result = self.sheet(c, scope) catch |err| {
            if (err != error.ViewCommandFailed) self.feedback(errors.describe(err), true);
            c.changed = true;
            return null;
        };
        if (result != null) self.close(c);
        return result;
    }

    fn sheet(self: *Manager, c: *ui.Context, scope: Scope) !?Change {
        const ink = T.palette(c);
        const a = c.alloc();
        ui.key(c, "view-files");
        if (T.dismissModal(c)) {
            if (!self.dirty) {
                self.close(c);
                return null;
            }
            self.feedback("尚未提交。可复制草稿，或选择放弃修改。", true);
        }
        const width = @min(c.size.w - 48, 700);
        const height = @min(c.size.h - 60, if (self.page == .current) @as(f32, 418) else 580);
        const card = ui.div(c).fixed().offset((c.size.w - width) / 2, (c.size.h - height) * 0.42).size(width, height).layer(9).occlude().shadowLg();
        const face = T.surface(card, .panel, 12, null);
        defer face.end();
        _ = face.content.clip().p(20).gap(12);
        const header = line(c);
        const title: S = switch (self.page) {
            .current => "管理视图",
            .entries => "管理现场",
            .text => "编辑 VIEW 文本",
            .files => "本机视图和模板",
            .session => "继续编辑",
        };
        ui.text(c, title, ink.title);
        const shown_id = if (self.page == .text) self.text_target else scope.id;
        label(c, c.print("{s} · {s}   /   #{d}", .{ scope.key.observer, scope.key.view_id, shown_id }), ink.detail);
        const back = self.page != .current and action(c, "back", if (self.dirty) "放弃修改并返回" else "返回", false, true);
        const done = action(c, "close", "完成", false, !self.dirty);
        header.end();
        if (back or done) {
            if (back) {
                self.page = .current;
                self.input.retireField(c);
                self.new_entry.retireField(c);
                self.dirty = false;
                self.feedback("", false);
            } else self.close(c);
            return null;
        }
        ctl.divider(c);
        switch (self.page) {
            .current => if (try self.currentPage(c, scope)) |change| return change,
            .entries => if (try self.entriesPage(c, scope)) |change| return change,
            .files => if (try self.filePage(c, scope)) |change| return change,
            .session => try self.sessionPage(c, scope),
            .text => if (try self.textPage(c, scope)) |change| return change,
        }
        const message = line(c);
        defer message.end();
        const status = if (self.message.text().len != 0) try a.dupe(u8, self.message.text()) else if (self.page == .entries) "路径绑定优先。没有绑定时，直接打开合成会使用最早保留的现场。" else "视图文件单独保存在本机，导出环境时不会随作品打包。";
        ui.access.describe(c, message.index, .{ .role = .static_text, .label = status, .target = ctl.target("viewFiles", "status") });
        label(c, status, T.tint(ink.detail, if (self.failed) ink.error_text else ink.quiet));
        return null;
    }

    fn currentPage(self: *Manager, c: *ui.Context, scope: Scope) !?Change {
        const ink = T.palette(c);
        const a = c.alloc();
        {
            const row = line(c);
            defer row.end();
            label(c, "为同一合成保留多份取景、选择和返回路径", ink.body);
            if (action(c, "entries", "管理现场…", false, true)) try self.listEntries(scope, a);
            if (action(c, "edit", "编辑 VIEW 文本", false, true)) try self.readText(c, scope, null);
        }
        {
            const row = line(c);
            defer row.end();
            const file = self.bound.text();
            label(c, if (file.len == 0) "临时视图 · 退出前可单独保存" else c.print("自动保存到   {s}.view", .{file}), ink.body);
            if (action(c, "session", "设置继续编辑…", false, true)) try self.listViews(scope, a);
        }
        {
            const row = line(c);
            defer row.end();
            const input = ctl.fieldTarget(c, &self.file, "文件名，不含 .view", "doc", null, ctl.target("viewFiles", "name"));
            const valid = self.file.text().len > 0;
            if (action(c, "save", "保存并自动更新", true, valid) or (valid and input.submitted)) try self.save(scope, a, false, true);
            if (action(c, "export", "存为副本", false, valid)) try self.save(scope, a, false, false);
            if (action(c, "template", "存为模板", false, valid)) try self.save(scope, a, true, false);
        }
        ui.text(c, "模板保留通用设置，加载时使用当前合成，不带原来的位置、选中和返回路径。", ink.detail);
        ctl.divider(c);
        ui.text(c, "在当前窗口打开另一份视图", ink.number);
        {
            const row = line(c);
            defer row.end();
            _ = ctl.fieldTarget(c, &self.new_id, "新视图名，留空自动编号", "", null, ctl.target("viewFiles", "newId"));
            if (action(c, "new", "新建", false, true)) return try self.create(scope, a, false);
            if (action(c, "duplicate", "复制当前现场", false, true)) return try self.create(scope, a, true);
            if (action(c, "files", "加载文件…", false, true)) try self.listFiles(scope, a);
        }
        return null;
    }

    fn entriesPage(self: *Manager, c: *ui.Context, scope: Scope) !?Change {
        const ink = T.palette(c);
        const a = c.alloc();
        const entries = self.entries;
        const active = try j.str(entries.list, "active");
        const rows = try j.list(try j.field(entries.list, "entries"));
        {
            const row = line(c);
            defer row.end();
            label(c, c.print("当前现场   {s}    ·    共 {d} 份", .{ active, rows.len }), ink.number);
            if (action(c, "refresh", "刷新", false, true)) {
                try self.listEntries(scope, a);
                return null;
            }
        }
        {
            const row = line(c);
            defer row.end();
            const input = ctl.fieldTarget(c, &self.new_entry, "新现场名", "", null, ctl.target("viewFiles", "entry"));
            const name = self.new_entry.text();
            if (action(c, "store", "复制并切换", true, name.len != 0) or (name.len != 0 and input.submitted)) {
                for (rows) |item| if (j.eq(name, try j.str(item, "entry"))) {
                    self.feedback("已有同名现场。可直接取回，或换个名称。", true);
                    return null;
                };
                const result = try self.call(scope, a, "view.store", try self.entryArgs(scope, a, name));
                return .{ .warning = try warnings(a, result) };
            }
        }
        const path = line(c).h(22);
        const route = try entries.routeLabel(a, scope.id);
        ui.access.describe(c, path.index, .{ .role = .static_text, .label = route, .target = ctl.target("viewFiles", "route") });
        label(c, route, ink.detail);
        path.end();
        ctl.divider(c);
        const list = ui.div(c).grow().wFull().gap(4).pr(10).scrollY();
        defer list.end();
        const revision = scope.session.borrow(scope.space) orelse return error.MissingSpace;
        const via = (try j.list(entries.route)).len != 0;
        const direct = try entries.binding(scope.id, false);
        const linked = if (via) try entries.binding(scope.id, true) else "";
        for (rows) |item| {
            const name = try j.str(item, "entry");
            const id = try j.number(try j.field(item, "target"));
            const current = j.eq(active, name);
            ui.key(c, name);
            const row = line(c);
            defer row.end();
            const comp = j.comp(a, revision.value, id) catch j.empty;
            const title = j.str(comp, "title") catch if (id == 0) "空白" else "合成缺失";
            if (current) ctl.led(c, ink.accent) else ui.div(c).size(7, 7).end();
            label(c, c.print("{s}    ·    #{d}  {s}", .{ name, id, title }), if (current) T.tint(ink.body, ink.accent) else ink.body);
            if (j.eq(name, self.removing)) {
                if (entryAction(c, "cancelForget", name, "取消", true, false)) {
                    self.removing = "";
                    self.feedback("", false);
                }
                if (entryAction(c, "confirmForget", name, "确认忘记", true, false)) {
                    _ = try self.call(scope, a, "view.forget", try self.entryArgs(scope, a, name));
                    try self.listEntries(scope, a);
                    self.feedback("已忘记这个现场和它的绑定。", false);
                    return null;
                }
                continue;
            }
            if (id == scope.id and id != 0) {
                const bound = j.eq(name, direct);
                if (entryAction(c, "default", name, if (bound) "解除默认" else "设为默认", true, bound)) {
                    try self.bindEntry(scope, a, name, false, bound);
                    return null;
                }
                if (via) {
                    const matched = j.eq(name, linked);
                    if (entryAction(c, "via", name, if (matched) "解除此路径" else "绑定此路径", true, matched)) {
                        try self.bindEntry(scope, a, name, true, matched);
                        return null;
                    }
                }
            }
            if (entryAction(c, "recall", name, if (current) "当前" else "取回", !current, false)) {
                const result = try self.call(scope, a, "view.recall", try self.entryArgs(scope, a, name));
                return .{ .warning = try warnings(a, result) };
            }
            if (entryAction(c, "editEntry", name, "编辑文本", true, false)) {
                try self.readText(c, scope, name);
                return null;
            }
            if (entryAction(c, "forgetEntry", name, "忘记", !current, false)) {
                self.removing = name;
                self.feedback("忘记现场会一并移除它的绑定，无法通过作品撤销恢复。", true);
            }
        }
        return null;
    }

    fn filePage(self: *Manager, c: *ui.Context, scope: Scope) !?Change {
        const ink = T.palette(c);
        ui.text(c, "打开副本会保留原文件。模板只能作为副本套用到当前合成。", ink.detail);
        const list = ui.div(c).grow().wFull().gap(6).scrollY();
        defer list.end();
        if (self.names.len == 0) ui.text(c, "还没有视图文件。先保存一份视图或模板。", ink.body);
        for (self.names) |entry| {
            const name = try j.text(entry);
            ui.key(c, name);
            const row = line(c);
            defer row.end();
            label(c, c.print("{s}.view", .{name}), ink.body);
            if (ctl.button(c, "打开副本", .{ .target = .{ .scope = "viewFiles", .action = "load", .id = c.print("viewFiles/load/{s}", .{name}) } }))
                return try self.load(scope, c.alloc(), name, false);
            if (ctl.button(c, "续写原文件", .{ .target = .{ .scope = "viewFiles", .action = "bind", .id = c.print("viewFiles/bind/{s}", .{name}) } }))
                return try self.load(scope, c.alloc(), name, true);
        }
        return null;
    }

    fn sessionPage(self: *Manager, c: *ui.Context, scope: Scope) !void {
        const ink = T.palette(c);
        ui.text(c, "勾选已绑定文件的视图。首个勾选项在主窗口，其他项各开一个窗口。", ink.detail);
        const list = ui.div(c).grow().wFull().gap(6).scrollY();
        var count: usize = 0;
        if (self.items.len == 0) ui.text(c, "请先为视图启用自动保存。", ink.body);
        for (self.items) |*item| {
            ui.key(c, item.file);
            const row = line(c);
            defer row.end();
            label(c, c.print("{s}.view   ·   {s} / {s}", .{ item.file, item.key.observer, item.key.view_id }), ink.body);
            if (ctl.button(c, if (item.selected) "已选择" else "选择", .{
                .selected = item.selected,
                .identity = "include",
                .width = 86,
                .target = .{ .scope = "viewFiles", .action = "include", .id = c.print("viewFiles/include/{s}", .{item.file}) },
            })) item.selected = !item.selected;
            if (item.selected) count += 1;
        }
        list.end();
        const row = line(c);
        defer row.end();
        if (action(c, "forget", "清除继续编辑记录", false, true)) try self.remember(scope, c.alloc(), true);
        ui.spacer(c);
        if (action(c, "remember", c.print("记住 {d} 份视图", .{count}), true, count != 0)) try self.remember(scope, c.alloc(), false);
    }

    fn textPage(self: *Manager, c: *ui.Context, scope: Scope) !?Change {
        const ink = T.palette(c);
        const row = line(c);
        label(c, c.print("现场   {s}   ·   {s}", .{ self.text_entry, if (self.dirty) "尚未提交" else "修改只影响这份现场" }), ink.detail);
        const reload = action(c, "reload", if (self.dirty) "放弃并重载" else "重新读取", false, true);
        const submit = action(c, "commit", "提交现场", true, self.dirty);
        row.end();
        if (reload) try self.readText(c, scope, self.text_entry);
        if (submit) return try self.writeText(c.alloc(), scope);

        const box = T.surface(ui.div(c).wFull().grow().clip(), .well, 6, null);
        defer box.end();
        _ = box.content.p(9).clip();
        const rect = c.rects.get(c.node(box.content.index).id);
        if (rect == null) c.frameIn(0);
        const height = if (rect) |r| r.h - 18 else 120;
        const count: u8 = @intFromFloat(std.math.clamp(@floor(height / c.text.font(.{ .size = 13 }).lineHeight()), 1, 255));
        ui.keyInt(c, self.generation);
        const start = c.a11y_items.items.len;
        const edit = ui.textArea(c, &self.input, .{
            .placeholder = "VIEW 视图 JSON",
            .submit_on_return = false,
            .accepts_tab = true,
            .width = .fill,
            .min_lines = count,
            .max_lines = count,
            .size = 13,
            .color = ink.text,
            .caret_color = ink.accent,
            .selection_color = ink.accent.alpha(0.24),
        });
        for (c.a11y_items.items[start..]) |*item| {
            if (item.role == .text_field) item.target = ctl.target("viewFiles", "text");
        }
        if (edit.changed) {
            self.dirty = !j.eq(self.input.text(), self.original);
            self.feedback("", false);
            c.changed = true;
        }
        return null;
    }
};
