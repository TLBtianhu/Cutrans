//! Session owns the registry and files. This page retains only display state.
const std = @import("std");
const nui = @import("nanoui");
const ui = nui.ui;
const host = @import("session");
const ctl = @import("../controls.zig");
const Downloads = @import("downloads.zig").Downloads;
const Dialogs = @import("../dialogs.zig").Dialogs;
const errors = @import("../errors.zig");
const theme = @import("inspector").theme;
const j = host.j;
const S = j.S;
const A = j.A;
const V = j.V;
const cwd = std.Io.Dir.cwd;
const heap = std.heap.c_allocator;
fn paragraph(c: *ui.Context) ui.TextStyle {
    return .{ .size = 13, .color = theme.palette(c).sub, .wrap = true, .leading = 1.3 };
}

const Category = struct { title: S, icon: S };

const Kind = enum { all, composition, editor, shared };
const kinds = [_]struct { Kind, S }{ .{ .all, "全部" }, .{ .composition, "合成" }, .{ .editor, "编辑器" }, .{ .shared, "公共库" } };

/// What installing this package gives a person.
fn kindOf(m: V) Kind {
    if (j.get(m, "projection") != null) return .composition;
    if (j.get(m, "editors") != null or j.get(m, "player") != null) return .editor;
    return .shared;
}

/// Files for other packages, without a line of code.
fn isData(set: *const host.Modules, m: V) bool {
    const item = set.installed(j.str(m, "name") catch return false) orelse return false;
    return item.files.len != 0 and item.pkg.source.code.len == 0;
}

fn category(m: V) Category {
    if (j.get(m, "projection") != null) return .{ .title = "合成", .icon = "square.stack.3d.up" };
    if (j.get(m, "editors")) |items| if (items.object.count() > 0) return .{ .title = "编辑器", .icon = "slider.horizontal.3" };
    if (j.get(m, "player") != null) return .{ .title = "播放器", .icon = "play.rectangle" };
    if (j.get(m, "implements") != null) return .{ .title = "算法实现", .icon = "function" };
    if (j.get(m, "formats") != null) return .{ .title = "格式", .icon = "doc.on.doc" };
    return .{ .title = "函数库", .icon = "function" };
}

const drawings = std.StaticStringMap(S).initComptime(.{
    .{ "image", "photo" },              .{ "film", "film" },
    .{ "sound", "waveform" },           .{ "voice", "mic" },
    .{ "music", "music.note" },         .{ "keys", "pianokeys" },
    .{ "mixer", "slider.vertical.3" },  .{ "layers", "square.3.layers.3d" },
    .{ "brush", "paintbrush.pointed" }, .{ "shape", "square.on.circle" },
    .{ "cube", "cube" },                .{ "caption", "captions.bubble" },
    .{ "figure", "figure.walk" },       .{ "cut", "scissors" },
    .{ "effect", "wand.and.stars" },    .{ "spark", "sparkles" },
    .{ "motion", "speedometer" },       .{ "extract", "arrow.up.forward.square" },
    .{ "number", "number" },            .{ "document", "doc.text" },
});

pub fn symbol(set: *const host.Modules, m: V) S {
    if (j.get(m, "icon")) |icon| if (drawings.get(icon.string)) |drawing| return drawing;
    if (isData(set, m)) return "shippingbox";
    const fallback = category(m).icon;
    const format = j.str(m, "projection") catch return fallback;
    const spec = set.format(format) orelse return fallback;
    const kind = j.str(spec, "present") catch return fallback;
    if (j.eq(kind, "audio")) return "waveform";
    if (j.eq(kind, "image")) return "photo";
    if (j.eq(kind, "av")) return "film";
    if (j.eq(kind, "value")) return "number";
    return fallback;
}

/// Repository entries have their own metadata. They are not declarations.
pub fn catalogSymbol(pkg: V) S {
    return drawings.get(j.str(pkg, "icon") catch "") orelse "shippingbox";
}

fn labelValue(c: *ui.Context, label: S, value: S) void {
    const ink = theme.palette(c);
    const row = ui.div(c).wFull().row().gap(12);
    defer row.end();
    const key = ui.div(c).w(58).pt(2.5);
    ui.text(c, label, ink.detail);
    key.end();
    const text = ui.div(c).grow().clip();
    defer text.end();
    ui.text(c, value, paragraph(c));
}

fn names(c: *ui.Context, m: V, key: S, label: S) !void {
    const value = j.get(m, key) orelse return;
    const a = c.alloc();
    const items = if (value == .object) value.object.keys() else blk: {
        const list = try j.list(value);
        const result = try a.alloc(S, list.len);
        for (result, list) |*out, item| out.* = try j.text(item);
        break :blk result;
    };
    if (items.len != 0) labelValue(c, label, try std.mem.join(a, "、", items));
}

pub fn matches(m: V, query: S) bool {
    return searchFields(m, query, category(m).title);
}

pub fn searchFields(m: V, query: S, kind: S) bool {
    var parts = std.mem.tokenizeAny(u8, query, &std.ascii.whitespace);
    words: while (parts.next()) |word| {
        for ([_]S{ "title", "name", "description", "projection" }) |key| {
            if (std.ascii.findIgnoreCase(j.str(m, key) catch "", word) != null) continue :words;
        }
        for ([_]S{ "formats", "implements" }) |key| {
            const declared = j.get(m, key) orelse continue;
            if (declared == .object) for (declared.object.keys()) |name| {
                if (std.ascii.findIgnoreCase(name, word) != null) continue :words;
            };
        }
        if (std.ascii.findIgnoreCase(kind, word) != null) continue;
        return false;
    }
    return true;
}

const State = struct {
    label: S,
    detail: S = "",

    fn color(self: State, c: *ui.Context) ui.Color {
        const ink = theme.palette(c);
        return if (self.detail.len == 0) ink.accent else ink.selected;
    }
};

fn state(a: A, session: *host.Session, name: S) State {
    if (!session.library.enabled(name)) return .{ .label = "已停用", .detail = "已隐藏本机的插件入口。已有合成和必要依赖仍然可用。" };
    // Reuse the registry's dependency checks. Short-lived diagnostics must
    // not accumulate permanently when a missing dependency is on screen.
    var probe = session.modules;
    probe.a = a;
    probe.require(name) catch |err| return .{
        .label = if (err == error.MissingDependency) "缺依赖" else "不可用",
        .detail = errors.message(a, err, probe.diagnostic),
    };
    return .{ .label = "就绪" };
}

pub const Library = struct {
    dialogs: ?*Dialogs = null,
    runtime_path: S = "",
    downloads: Downloads = .{},
    search: ui.TextBuffer = .{},
    path: ui.TextBuffer = .{},
    selected: ui.TextBuffer = .{},
    message: ui.TextBuffer = .{},
    problem: bool = false,
    raw: bool = false,
    by_path: bool = false,
    kind: Kind = .all,
    reset_list: bool = false,
    /// Set after a refusal that a person may overrule: which version it was.
    refused: ui.TextBuffer = .{},
    shelf: ?V = null,
    shelf_arena: std.heap.ArenaAllocator = .init(heap),
    shelf_at: u64 = 0,
    shelf_changes: u64 = 0,

    pub fn deinit(self: *Library) void {
        self.downloads.deinit();
        self.refused.deinit();
        self.shelf_arena.deinit();
        self.search.deinit();
        self.path.deinit();
        self.selected.deinit();
        self.message.deinit();
    }

    fn choose(self: *Library, name: S) void {
        self.selected.set(name);
        self.raw = false;
        self.refused.clear();
    }

    /// Versions and their users come from files. The page paints for every
    /// pointer move, so they are read again at most once a second.
    fn versions(self: *Library, session: *host.Session) !V {
        const now = host.playback.now(session.io);
        if (self.shelf == null or self.shelf_changes != session.library.changes or now -| self.shelf_at > 1_000_000_000) {
            _ = self.shelf_arena.reset(.retain_capacity);
            self.shelf = null;
            var why: ?S = null;
            self.shelf = try session.call(self.shelf_arena.allocator(), "library", j.empty, &why);
            self.shelf_at = now;
            self.shelf_changes = session.library.changes;
        }
        return self.shelf.?;
    }

    /// plugin is a name, or name@digest for one version only.
    fn uninstall(self: *Library, session: *host.Session, a: A, plugin: S, force: bool) !void {
        self.downloads.hide_result = true;
        const at = std.mem.findScalar(u8, plugin, '@') orelse plugin.len;
        const name = plugin[0..at];
        var args = try j.obj(a, .{ .plugin = j.string(name), .force = V{ .bool = force } });
        if (at < plugin.len) try args.object.put(a, "digest", j.string(plugin[at + 1 ..]));
        var why: ?S = null;
        self.refused.clear();
        _ = session.call(a, "uninstall", args, &why) catch |err| {
            self.problem = true;
            const reason = errors.message(a, err, why orelse "");
            if (err == error.PackageInEnvironments) {
                self.message.set(try a.print("{s}。卸载不会改动它们，但在装回这一版之前打不开。", .{reason}));
                return self.refused.set(plugin);
            }
            return self.message.set(try a.print("{s} 没有卸载。{s}", .{ name, reason }));
        };
        self.problem = false;
        self.message.set(try a.print("已卸载 {s}", .{name}));
        if (session.modules.manifest(name) == null) self.choose("");
    }

    fn install(self: *Library, session: *host.Session, a: A, paths: []const S) !void {
        if (paths.len == 0) return error.NoPluginFiles;
        var files = try std.json.Array.initCapacity(a, paths.len);
        for (paths) |file| files.appendAssumeCapacity(j.string(file));
        try self.downloads.start(session, a, "download.start", try j.obj(a, .{ .paths = V{ .array = files } }));
        self.downloads.available = false;
        self.downloads.select_local = true;
        self.message.clear();
        self.refused.clear();
    }

    fn reveal(self: *Library, name: S) void {
        self.downloads.available = false;
        self.kind = .all;
        self.search.clear();
        self.choose(name);
        self.reset_list = true;
    }

    fn fromPath(self: *Library, session: *host.Session, a: A, source: S) !void {
        const path = std.mem.trim(u8, source, &std.ascii.whitespace);
        if (!std.fs.path.isAbsolute(path)) return error.ExpectedAbsolutePath;
        // Directory discovery, validation and installation share one worker.
        try self.install(session, a, &.{path});
    }

    fn factory(self: *Library, session: *host.Session, a: A) !?S {
        const root = try host.paths.installationDir(session.io, a);
        // Complete packages include files that a .cti by itself cannot carry.
        for ([_]S{ "Packages", "Plugins" }) |name| {
            const path = try std.fs.path.join(a, &.{ root, name });
            if (cwd().access(session.io, path, .{})) |_| return path else |_| {}
        }
        if (try host.paths.application(a) != null) return null;
        // Unbundled development builds can use an external runtime and kit.
        const runtime = if (self.runtime_path.len > 0) self.runtime_path else if (std.c.getenv("CUTRANS_RUNTIME")) |s| std.mem.span(s) else "";
        if (std.fs.path.dirname(runtime)) |dir| {
            for ([_]S{ "../Packages", "../Plugins" }) |rel| {
                const path = try std.fs.path.resolve(a, &.{ dir, rel });
                if (cwd().access(session.io, path, .{})) |_| return path else |_| {}
            }
        }
        return null;
    }

    /// False when this copy of the application ships without a plugin folder.
    pub fn installFactory(self: *Library, session: *host.Session, a: A) !bool {
        const dir = try self.factory(session, a) orelse {
            self.downloads.available = true;
            self.downloads.check_index = true;
            self.problem = false;
            self.refused.clear();
            self.message.set("应用旁没有出厂安装包。可以从仓库选择插件，也可以在「已安装」页导入本地文件。");
            return false;
        };
        self.path.set(dir);
        try self.fromPath(session, a, dir);
        return true;
    }

    fn open(self: *Library, session: *host.Session, a: A, folder: bool) !void {
        try self.dialogs.?.open(if (folder) .install_folder else .install_files, "", .{
            .title = if (folder) "安装文件夹内的全部插件" else "选择 Cutrans 插件",
            .button = "安装",
            .files = !folder,
            .directories = folder,
            .multiple = !folder,
            .extensions = if (folder) &.{} else &.{"cti"},
            .directory = try self.factory(session, a) orelse "",
        });
    }

    pub fn picked(self: *Library, session: *host.Session, a: A, answer: @import("../dialogs.zig").Answer) !void {
        const paths = answer.values;
        if (answer.action == .repository) return self.setRepository(session, a, paths[0]);
        if (paths.len == 1) self.path.set(paths[0]);
        if (answer.action == .install_folder) return self.fromPath(session, a, paths[0]);
        return self.install(session, a, paths);
    }

    pub fn setRepository(self: *Library, session: *host.Session, a: A, path: S) !void {
        self.downloads.available = true;
        self.downloads.source.set(path);
        self.downloads.editing_source = true;
        try self.downloads.refresh(session, a);
        self.message.clear();
    }

    fn toolbar(self: *Library, c: *ui.Context, session: *host.Session, width: f32) !void {
        const a = c.alloc();
        const d = &self.downloads;
        {
            const bar = ui.div(c).row().h(34).wFull().gap(8).itemsCenter();
            defer bar.end();
            const wide = width >= 800;
            if (ctl.button(c, "已安装", .{ .tab = true, .selected = !d.available, .target = ctl.target("library", "installed") })) d.available = false;
            if (ctl.button(c, "可下载", .{ .tab = true, .selected = d.available, .target = ctl.target("library", "available") }) and !d.available) {
                d.available = true;
                d.check_index = true;
                self.message.clear();
                self.refused.clear();
            }
            if (d.available) {
                if (self.dialogs) |dialogs| {
                    if (ctl.button(c, "本地仓库…", .{ .icon = "folder", .enabled = !d.busy, .target = ctl.target("repository", "folder") })) {
                        try dialogs.open(.repository, "", .{ .title = "选择插件仓库", .files = false, .directories = true });
                    }
                }
                if (try d.sourceBar(c, session)) self.message.clear();
                return;
            }
            ui.div(c).grow().end();
            if (ctl.button(c, "安装文件…", .{ .icon = if (wide) "plus" else "", .primary = true, .enabled = !d.busy })) try self.open(session, a, false);
            if (ctl.button(c, "安装文件夹…", .{ .icon = if (wide) "folder" else "", .enabled = !d.busy })) try self.open(session, a, true);
            if (ctl.button(c, "按路径", .{ .icon = if (wide) "terminal" else "", .selected = self.by_path })) self.by_path = !self.by_path;
            if (ctl.button(c, "安装出厂包", .{ .icon = if (wide) "shippingbox" else "", .enabled = !d.busy, .target = ctl.target("library", "factory") })) {
                _ = try self.installFactory(session, a);
            }
        }
        if (!self.by_path) return;
        const bar = ui.div(c).row().wFull().h(34).gap(8).itemsCenter();
        defer bar.end();
        const typed = ctl.field(c, &self.path, "输入 .cti 文件或文件夹的绝对路径", "folder", null);
        if (ctl.button(c, "安装", .{ .icon = "arrow.down.circle", .enabled = !d.busy and self.path.text().len > 0 }) or (typed.submitted and !d.busy)) try self.fromPath(session, a, self.path.text());
    }

    /// Returns what to uninstall, if a person asked for it.
    fn detail(self: *Library, c: *ui.Context, session: *host.Session, m: V, can_create: bool, wanted: *?S) !?S {
        const ink = theme.palette(c);
        const a = c.alloc();
        const name = try j.str(m, "name");
        const status = state(a, session, name);
        const bar = ui.div(c).wFull().h(44).row().itemsCenter().gap(10);
        ctl.tile(c, symbol(&session.modules, m), 38, false);
        const title = ui.div(c).grow().clip().gap(4).tooltip(name, .{});
        ui.text(c, try j.str(m, "title"), ink.title);
        ui.text(c, name, ink.detail);
        title.end();
        if (can_create and kindOf(m) == .composition and status.detail.len == 0) {
            if (ctl.button(c, "新建合成", .{ .primary = true, .icon = "plus", .target = ctl.target("library", "create") })) wanted.* = name;
        }
        if (ctl.button(c, if (self.raw) "收起声明" else "查看声明", .{ .icon = "doc.text", .selected = self.raw })) {
            self.raw = !self.raw;
            c.changed = true;
        }
        const known = try a.dupe(u8, name);
        var remove: ?S = if (ctl.button(c, "卸载", .{ .icon = "trash", .danger = true })) known else null;
        bar.end();
        ctl.divider(c);
        ui.key(c, if (self.raw) try a.print("manifest-{s}", .{name}) else name);
        if (self.raw) {
            const surface = theme.surface(ui.div(c).wFull().grow(), .well, 7, null);
            defer surface.end();
            _ = surface.content.p(12).scrollY();
            const json = try std.json.Stringify.valueAlloc(a, m, .{ .whitespace = .indent_2 });
            ui.text(c, json, .{ .mono = true, .wrap = true, .size = 12, .color = ink.sub, .leading = 1.25 });
            return remove;
        }
        const scroll = ui.div(c).wFull().grow().gap(12).pr(8).scrollY();
        defer scroll.end();
        {
            const summary = ui.div(c).wFull().row().itemsCenter().gap(8);
            defer summary.end();
            ctl.led(c, status.color(c));
            ui.text(c, status.label, theme.tint(ink.number, status.color(c)));
            ui.textf(c, ink.detail, "{s}   ·   ABI {d}", .{ if (isData(&session.modules, m)) "数据包" else category(m).title, (try j.field(m, "abi")).integer });
            if (session.library.hasEntry(name)) {
                ui.div(c).grow().end();
                const active = session.library.enabled(name);
                const toggle = ui.div(c).tooltip("仅影响本机的新建和编辑入口，已有合成和必要依赖照常使用", .{});
                defer toggle.end();
                if (ctl.button(c, if (active) "停用" else "启用", .{
                    .icon = "power",
                    .primary = !active,
                    .target = if (active) ctl.target("library", "disable") else ctl.target("library", "enable"),
                })) {
                    var why: ?S = null;
                    const args = try j.obj(a, .{ .plugin = j.string(known), .enabled = V{ .bool = !active } });
                    self.message.clear();
                    self.refused.clear();
                    self.downloads.hide_result = true;
                    _ = session.call(a, "plugin.set", args, &why) catch |err| {
                        self.problem = true;
                        self.message.set(errors.message(a, err, why orelse ""));
                    };
                    return null;
                }
            }
        }
        if (status.detail.len != 0) ui.text(c, status.detail, theme.tint(paragraph(c), ink.selected));
        if (j.get(m, "description")) |desc| ui.text(c, desc.string, paragraph(c));
        if (j.get(m, "projection")) |value| labelValue(c, "投影", value.string);
        try names(c, m, "formats", "格式");
        try names(c, m, "implements", "可供动作选用");
        try names(c, m, "actions", "动作");
        try names(c, m, "editors", "编辑器");
        try names(c, m, "link", "链接库");
        try names(c, m, "frameworks", "框架");
        {
            // Removing a package that others need is refused. Say so first.
            var users: std.ArrayList(S) = .empty;
            for (session.modules.packages.values()) |e| {
                if (j.has(j.get(e.pkg.manifest, "requires") orelse .null, name)) try users.append(a, try j.str(e.pkg.manifest, "title"));
            }
            if (users.items.len != 0) labelValue(c, "用到它的", try std.mem.join(a, "、", users.items));
        }
        try self.editions(c, session, known, &remove);
        if (j.get(m, "data")) |list| for (try j.list(list)) |item| {
            const here = session.modules.manifest(item.string);
            labelValue(c, "数据包", if (here) |data| try j.str(data, "title") else c.print("{s} 还没有安装，相关功能暂时不能用", .{item.string}));
        };
        const deps = if (j.get(m, "requires")) |value| try j.list(value) else &.{};
        if (deps.len == 0) {
            labelValue(c, "依赖", "无");
        } else {
            ui.textf(c, ink.detail, "依赖 · {d}", .{deps.len});
            for (deps) |dep| {
                const present = session.modules.manifest(dep.string) != null;
                ui.key(c, dep.string);
                const row = ui.div(c).h(34).wFull().control();
                const it = if (present) c.interact(row.index, .{ .focusable = true }) else null;
                c.addA11y(row.index, .button, dep.string, if (present) "查看依赖" else "未安装", false, present);
                const link = theme.surface(row, .well, 6, it);
                _ = link.content.row().gap(8).px(9).itemsCenter();
                ui.icon(c, "link", .{ .size = 13, .color = ink.quiet });
                const bound = ui.div(c).grow().clip();
                ui.text(c, dep.string, ink.body);
                bound.end();
                ui.text(c, if (present) "查看" else "未安装", theme.tint(ink.detail, if (present) ink.accent else ink.selected));
                if (present) ui.icon(c, "chevron.right", .{ .size = 10, .color = ink.accent });
                link.end();
                if (it != null and it.?.clicked) {
                    self.search.clear();
                    self.choose(dep.string);
                    self.reset_list = true;
                    c.changed = true;
                }
            }
        }
        return remove;
    }

    /// Every version on disk, and which environments count on it.
    fn editions(self: *Library, c: *ui.Context, session: *host.Session, name: S, remove: *?S) !void {
        const ink = theme.palette(c);
        const a = c.alloc();
        var rows: std.ArrayList(V) = .empty;
        for (try j.list(try j.field(try self.versions(session), "packages"))) |row| {
            if (j.eq(try j.str(row, "name"), name)) try rows.append(a, row);
        }
        ui.textf(c, ink.detail, "已装版本 · {d}", .{rows.items.len});
        for (rows.items) |row| {
            const digest = try a.dupe(u8, try j.str(row, "digest"));
            const newest = (try j.field(row, "newest")).bool;
            ui.key(c, digest);
            const line = theme.surface(ui.div(c).h(44).wFull(), .well, 6, null);
            defer line.end();
            _ = line.content.row().gap(10).px(11).itemsCenter();
            ctl.led(c, if (newest) ink.accent else ink.quiet);
            const texts = ui.div(c).grow().clip().gap(3).tooltip(digest, .{});
            const size: f64 = @floatFromInt((try j.field(row, "size")).integer);
            ui.textf(c, ink.body, "第 {d} 版{s}   ·   {s}", .{ (try j.field(row, "release")).integer, if (newest) "，新环境用这一版" else "", if (size >= 1e9) c.print("{d:.1} GB", .{size / 1e9}) else if (size >= 1e6) c.print("{d:.1} MB", .{size / 1e6}) else c.print("{d:.0} KB", .{@ceil(size / 1e3)}) });
            const users = try j.list(try j.field(row, "environments"));
            const labels = try a.alloc(S, users.len);
            for (labels, users) |*out, user| out.* = user.string;
            ui.text(c, if (users.len == 0) "没有环境在用" else c.print("在用：{s}", .{try std.mem.join(a, "、", labels)}), ink.detail);
            texts.end();
            if (rows.items.len > 1 and theme.iconButton(c, "trash", c.print("只卸载第 {d} 版", .{(try j.field(row, "release")).integer}), true)) remove.* = try a.print("{s}@{s}", .{ name, digest });
        }
    }

    /// Returns a package to make a composition from, in the open space.
    pub fn show(self: *Library, c: *ui.Context, session: *host.Session, can_create: bool) !?S {
        var wanted: ?S = null;
        try self.page(c, session, can_create, &wanted);
        return wanted;
    }

    fn page(self: *Library, c: *ui.Context, session: *host.Session, can_create: bool, wanted: *?S) !void {
        const ink = theme.palette(c);
        const a = c.alloc();
        const root = ui.div(c).sizeFull().p(14).gap(10).clip();
        defer root.end();
        const width = if (c.rects.get(c.node(root.index).id)) |r| r.w else c.size.w;
        const d = &self.downloads;
        const transfer = try d.poll(session, a);
        if (d.select_local and !d.busy) {
            d.select_local = false;
            const installed = try j.str(transfer, "plugin");
            if (!d.available and installed.len > 0) self.reveal(installed);
        }
        self.toolbar(c, session, width) catch |err| {
            self.problem = true;
            d.hide_result = true;
            self.refused.clear();
            self.message.set(errors.describe(err));
        };
        try d.progress(c, session, transfer);
        if (d.available) {
            if (self.message.text().len != 0) ui.text(c, self.message.text(), theme.tint(paragraph(c), if (self.problem) ink.error_text else ink.sub));
            const name = d.catalog(c, session, width, transfer) catch |err| {
                self.problem = true;
                self.message.set(errors.describe(err));
                return;
            };
            if (name) |installed| self.reveal(installed);
            return;
        }
        const all = try j.list(try session.modules.all(a));
        const content = ui.div(c).wFull().grow().row().gap(10).clip();
        defer content.end();
        var selected: ?V = null;
        {
            const pane = theme.surface(ui.div(c).w(@min(332, width * 0.37)).hFull().clip(), .panel, 8, null);
            defer pane.end();
            _ = pane.content.p(8).gap(8).clip();
            const bar = ui.div(c).row().wFull().h(32).itemsCenter().gap(5);
            const search = ctl.field(c, &self.search, "筛选插件", "magnifyingglass", null);
            if (theme.iconButton(c, "xmark", "清除筛选", self.search.text().len > 0)) {
                self.search.clear();
                self.reset_list = true;
            }
            bar.end();
            {
                const chips = ui.div(c).row().wFull().h(28).gap(4).itemsCenter();
                defer chips.end();
                for (kinds) |entry| {
                    const kind, const label = entry;
                    if (ctl.button(c, label, .{ .tab = true, .selected = self.kind == kind, .target = .{ .id = c.print("library/{s}", .{@tagName(kind)}), .scope = "library", .action = "filter" } })) {
                        self.kind = kind;
                        self.reset_list = true;
                    }
                }
            }
            var found: std.ArrayList(V) = .empty;
            var selected_row: usize = 0;
            for (all) |m| {
                if (!matches(m, self.search.text())) continue;
                if (self.kind != .all and kindOf(m) != self.kind) continue;
                try found.append(a, m);
                if (j.eq(try j.str(m, "name"), self.selected.text())) {
                    selected = m;
                    selected_row = found.items.len - 1;
                }
            }
            if (selected == null and found.items.len > 0) selected = found.items[0];
            ui.textf(c, ink.detail, "{d} 个{s}", .{ found.items.len, if (found.items.len != all.len) c.print("，共 {d} 个", .{all.len}) else "" });
            const region = ui.div(c).grow().wFull().clip();
            defer region.end();
            const offset: ?f32 = if (self.reset_list) @floatFromInt(48 * selected_row) else if (search.changed) 0 else null;
            var rows = ui.list(c, .{ .count = found.items.len, .row_height = 48, .scroll_to = offset });
            defer rows.end();
            self.reset_list = false;
            while (rows.next()) |i| {
                const m = found.items[i];
                const name = try j.str(m, "name");
                const status = state(a, session, name);
                ui.key(c, name);
                const row = ui.div(c).row().wFull().h(48).px(9).gap(9).itemsCenter().control().rounded(6);
                const it = c.interact(row.index, .{ .focusable = true });
                const active = j.eq(try j.str(selected.?, "name"), name);
                c.addA11y(row.index, .button, name, status.label, active, true);
                theme.row(row, it, active);
                ui.icon(c, symbol(&session.modules, m), .{ .size = 15, .frame = 18, .color = if (active) ink.accent else ink.quiet });
                const caption = ui.div(c).grow().gap(4).clip();
                ui.text(c, try j.str(m, "title"), theme.tint(ink.body, if (active) ink.active_text else ink.text));
                ui.text(c, name, ink.detail);
                caption.end();
                // Working is the normal case. Only trouble gets a word.
                if (status.detail.len != 0) {
                    ctl.led(c, status.color(c));
                    ui.text(c, status.label, theme.tint(ink.detail, status.color(c)));
                }
                row.end();
                if (it.clicked) {
                    selected = m;
                    self.choose(name);
                    c.changed = true;
                }
            }
        }
        const pane = theme.surface(ui.div(c).grow().hFull().clip(), .panel, 8, null);
        defer pane.end();
        _ = pane.content.p(16).gap(12).clip();
        for (session.library.broken.items) |b| {
            const path = b.path[session.home.len + 1 ..];
            ui.key(c, path);
            ui.text(c, c.print("{s} 读不出来。{s}。其他插件不受影响，重装这个插件就能修好。", .{ path, errors.message(a, b.err, b.detail) }), theme.tint(paragraph(c), ink.selected));
        }
        if (self.message.text().len != 0) {
            const row = ui.div(c).wFull().row().gap(10).itemsCenter();
            defer row.end();
            const message = ui.div(c).grow().maxH(78).scrollY();
            ui.text(c, self.message.text(), theme.tint(paragraph(c), if (self.problem) ink.selected else ink.active_text));
            message.end();
            if (self.refused.text().len != 0) {
                if (ctl.button(c, "仍然卸载", .{ .icon = "trash", .danger = true, .target = ctl.target("library", "force") })) {
                    c.changed = true;
                    try self.uninstall(session, a, try a.dupe(u8, self.refused.text()), true);
                    // The declaration on screen may be the one that went.
                    return;
                }
            }
        }
        if (selected) |m| {
            if (try self.detail(c, session, m, can_create, wanted)) |target| {
                c.changed = true;
                return self.uninstall(session, a, target, false);
            }
        } else {
            const empty = ui.div(c).sizeFull().center().gap(10);
            defer empty.end();
            ctl.tile(c, "shippingbox", 50, false);
            ui.text(c, if (all.len == 0) "还没有安装插件" else "没有匹配的插件", ink.title);
            ui.text(c, if (all.len == 0) "选择 .cti 文件，或安装整个插件文件夹" else "试试其他包名或标题", ink.detail);
        }
    }
};

test "plugin library installs, searches, opens declarations and removes through Session" {
    const runtime = std.mem.span(std.c.getenv("CUTRANS_TEST_LLVM") orelse return error.SkipZigTest);
    const scratch = std.mem.span(std.c.getenv("CUTRANS_SCRATCH_DIR") orelse return error.SkipZigTest);
    const io = std.testing.io;
    const sample_path = std.mem.span(std.c.getenv("CUTRANS_TEST_LIBRARY_CTI") orelse return error.SkipZigTest);
    var arena = std.heap.ArenaAllocator.init(heap);
    defer arena.deinit();
    const a = arena.allocator();
    var random: [8]u8 = undefined;
    io.random(&random);
    const home = try a.print("{s}/library-{x}", .{ scratch, random });
    try cwd().createDir(io, home, .default_dir);
    defer cwd().deleteTree(io, home) catch @panic("test cleanup failed");
    var session = try host.Session.init(io, a, home, runtime);
    defer session.deinit();
    const Window = struct {
        session: *host.Session,
        page: Library = .{},
        failure: ?anyerror = null,
        fn draw(self: *@This(), c: *ui.Context) void {
            self.session.repository.pump(self.session);
            const ink = theme.palette(c);
            const page = ui.div(c).sizeFull().bg(ink.dark);
            defer page.end();
            _ = self.page.show(c, self.session, false) catch |err| {
                self.failure = err;
                return;
            };
        }
        fn wait(self: *@This(), tester: *ui.Tester) !void {
            const start = host.playback.now(self.session.io);
            while (self.page.downloads.busy) {
                if (host.playback.now(self.session.io) -| start > 30 * std.time.ns_per_s) return error.Timeout;
                try std.Io.sleep(self.session.io, .fromMilliseconds(20), .awake);
                tester.frame();
                if (self.failure) |err| return err;
            }
            tester.frame();
        }
    };
    var window = Window{ .session = &session, .page = .{ .runtime_path = runtime } };
    defer window.page.deinit();
    var screen: ui.Tester = undefined;
    try screen.init(heap, .init(&window, Window.draw), .{ .width = 940, .height = 610, .dark = true, .scale = 1 });
    defer screen.deinit();
    screen.frame();
    if (window.failure) |err| return err;
    try std.testing.expect(screen.hasText("还没有安装插件"));
    try screen.clickText("安装出厂包");
    try window.wait(&screen);
    if (window.failure) |err| return err;
    try std.testing.expect(session.modules.manifest("ct.mixer") != null);
    if (std.c.getenv("CUTRANS_PROOF_DIR")) |proof| try screen.screenshot(try a.print("{s}/library.png", .{std.mem.span(proof)}));
    window.page.search.focus();
    screen.frame();
    screen.typeText("CT.MIXER");
    screen.frame();
    try std.testing.expect(screen.hasText("ct.mixer") and !screen.hasText("ct.ai"));
    try screen.clickText("ct.mixer");
    screen.frame();
    if (std.c.getenv("CUTRANS_PROOF_DIR")) |proof| try screen.screenshot(try a.print("{s}/mixer.png", .{std.mem.span(proof)}));
    try screen.clickText("查看声明");
    screen.frame();
    try std.testing.expect(screen.hasText("收起声明"));
    if (std.c.getenv("CUTRANS_PROOF_DIR")) |proof| try screen.screenshot(try a.print("{s}/manifest.png", .{std.mem.span(proof)}));
    try screen.clickText("收起声明");
    screen.frame();
    try screen.clickText("ct.media");
    screen.frame();
    try std.testing.expectEqualStrings("ct.media", window.page.selected.text());
    try screen.clickText("按路径");
    screen.frame();
    window.page.path.focus();
    screen.frame();
    screen.typeText(sample_path);
    screen.frame();
    screen.key(.enter);
    try window.wait(&screen);
    try std.testing.expect(session.modules.manifest("demo.scale") != null);
    try screen.clickText("卸载");
    screen.frame();
    try std.testing.expect(session.modules.manifest("demo.scale") == null);
    const folder = try a.print("{s}/extras", .{home});
    try cwd().createDir(io, folder, .default_dir);
    try cwd().writeFile(io, .{
        .sub_path = try a.print("{s}/scale.cti", .{folder}),
        .data = try cwd().readFileAlloc(io, sample_path, a, .unlimited),
    });
    try cwd().writeFile(io, .{ .sub_path = try a.print("{s}/damaged.cti", .{folder}), .data = "bad" });
    window.page.path.set(folder);
    screen.frame();
    try screen.clickText("安装");
    try window.wait(&screen);
    try std.testing.expect(session.modules.manifest("demo.scale") != null);
    try std.testing.expect(screen.containsText("damaged.cti"));
    if (window.failure) |err| return err;
}
