//! The catalogue and the install job belong to Session. Each window keeps
//! only its query, source field and whether to show the last receipt.
const std = @import("std");
const ui = @import("nanoui").ui;
const host = @import("session");
const theme = @import("inspector").theme;
const ctl = @import("../controls.zig");
const errors = @import("../errors.zig");
const library = @import("library.zig");
const j = host.j;
const V = j.V;
const A = j.A;
const S = j.S;

fn size(c: *ui.Context, bytes: i64) S {
    const n: f64 = @floatFromInt(bytes);
    if (n >= 1e9) return c.print("{d:.2} GB", .{n / 1e9});
    if (n >= 1e6) return c.print("{d:.1} MB", .{n / 1e6});
    if (n >= 1e3) return c.print("{d:.0} KB", .{@ceil(n / 1e3)});
    return c.print("{d} B", .{bytes});
}

fn request(session: *host.Session, a: A, op: S, args: V) !V {
    var why: ?S = null;
    return session.call(a, op, args, &why);
}

pub const Downloads = struct {
    source: ui.TextBuffer = .{},
    editing_source: bool = false,
    search: ui.TextBuffer = .{},
    available: bool = false,
    check_index: bool = false,
    select_local: bool = false,
    busy: bool = false,
    hide_result: bool = false,
    service_generation: ?u64 = null,
    service_arena: std.heap.ArenaAllocator = .init(std.heap.page_allocator),
    selected_services: V = j.empty,

    pub fn deinit(d: *Downloads) void {
        d.source.deinit();
        d.search.deinit();
        d.service_arena.deinit();
    }

    const Repair = enum { ready, missing, manual };

    /// The catalogue describes what to offer on a fresh machine. Show
    /// the actual selection first and read the registry only on change.
    fn serviceLabel(d: *Downloads, c: *ui.Context, session: *host.Session, key: S, preset: V, repair: *Repair) !S {
        if (d.service_generation != session.library.changes) {
            _ = d.service_arena.reset(.free_all);
            const a = d.service_arena.allocator();
            d.selected_services = j.empty;
            const listing = host.services.list(&session.modules, a, j.empty) catch |err| {
                repair.* = .manual;
                if (err == error.InvalidProviders) return c.print("{s}（服务选择设置无效）", .{key});
                return err;
            };
            for ((try j.field(listing, "providers")).array.items) |row| {
                if ((try j.field(row, "selected")).bool)
                    try d.selected_services.object.put(a, try j.str(row, "service"), try j.field(row, "name"));
            }
            d.service_generation = session.library.changes;
        }
        if (j.get(d.selected_services, key)) |active| return c.print("{s} → {s}", .{ key, active.string });
        const pin = try host.services.chosen(c.alloc(), key, null);
        const target = pin orelse (j.str(preset, key) catch {
            repair.* = .manual;
            return c.print("{s}（待安装）", .{key});
        });
        const enabled = session.modules.enabled(target);
        if (!enabled) {
            repair.* = .manual;
        } else if (repair.* == .ready) repair.* = .missing;
        const state = if (!enabled) "已停用" else if (pin != null) "指定" else "推荐";
        return c.print("{s}（{s} {s}）", .{ key, state, target });
    }

    pub fn poll(d: *Downloads, session: *host.Session, a: A) !V {
        const v = try request(session, a, "download.status", j.empty);
        const address = try j.str(v, "source");
        if (!d.editing_source and !j.eq(address, d.source.text())) d.source.set(address);
        d.busy = j.eq(try j.str(v, "status"), "running");
        if (d.busy) d.hide_result = false;
        return v;
    }

    pub fn start(d: *Downloads, session: *host.Session, a: A, op: S, args: V) !void {
        _ = try request(session, a, op, args);
        d.hide_result = false;
        d.busy = true;
        d.check_index = false;
    }

    pub fn refresh(d: *Downloads, session: *host.Session, a: A) !void {
        const path = std.mem.trim(u8, d.source.text(), &std.ascii.whitespace);
        try d.start(session, a, "repository.refresh", if (d.editing_source) try j.obj(a, .{ .path = j.string(path) }) else j.empty);
        d.editing_source = false;
    }

    pub fn sourceBar(d: *Downloads, c: *ui.Context, session: *host.Session) !bool {
        const field = ctl.fieldTarget(c, &d.source, "仓库网址或文件夹路径，留空使用默认仓库", "link", null, ctl.target("repository", "source"));
        if (field.changed) d.editing_source = true;
        if (ctl.button(c, "刷新", .{ .icon = "arrow.clockwise", .enabled = !d.busy, .target = ctl.target("repository", "refresh") }) or (field.submitted and !d.busy)) {
            try d.refresh(session, c.alloc());
            c.animationFrame();
            return true;
        }
        return false;
    }

    /// Progress may originate in another window or through MCP. Use the
    /// server's unit so a batch of files is never presented as bytes.
    pub fn progress(d: *Downloads, c: *ui.Context, session: *host.Session, status: V) !void {
        if (d.busy) c.animationFrame();
        const state = try j.str(status, "status");
        const running = j.eq(state, "running");
        if (d.hide_result or j.eq(state, "idle") or running != d.busy) return;
        const stage_name = try j.str(status, "stage");
        const plugin = try j.str(status, "plugin");
        const stage = if (running and plugin.len > 0) c.print("{s}  ·  {s}", .{ stage_name, plugin }) else stage_name;
        const message = try j.str(status, "message");
        const installed = try j.number(try j.field(status, "installed"));
        const done = try j.number(try j.field(status, "bytes"));
        const total = try j.number(try j.field(status, "total"));
        const failed = j.eq(state, "failed");
        const ink = theme.palette(c);
        const bar = ui.div(c).wFull().row().itemsCenter().gap(10);
        defer bar.end();
        ctl.led(c, if (failed) ink.error_text else if (running) ink.accent else ink.quiet);
        const info = ui.div(c).grow().gap(6).clip();
        const local = j.eq(try j.str(status, "unit"), "package");
        const detail = if (running and total > 0)
            if (local) c.print("{d} / {d} 个包", .{ done, total }) else c.print("{s} / {s}", .{ size(c, done), size(c, total) })
        else if (session.repository.failure()) |err| blk: {
            const code = @errorName(err);
            const path = if (std.mem.startsWith(u8, message, code)) message[code.len..] else message;
            const reason = errors.message(c.alloc(), err, path);
            break :blk if (installed != 0) c.print("已安装 {d} 个包，部分失败。{s}", .{ installed, reason }) else reason;
        } else if (installed > 0)
            c.print("新增 {d} 个包", .{installed})
        else if (j.eq(state, "ready"))
            if (local) "这些包已安装" else c.print("仓库中有 {d} 个包", .{session.repository.entries().len})
        else
            message;
        const caption = if (detail.len == 0) stage else c.print("{s}  ·  {s}", .{ stage, detail });
        const fraction = if (total > 0) std.math.clamp(@as(f32, @floatFromInt(done)) / @as(f32, @floatFromInt(total)), 0, 1) else 0;
        ui.access.describe(c, info.index, .{ .role = if (running) .progress_indicator else .static_text, .label = caption, .value = state, .progress_percent = if (running and total > 0) @intFromFloat(100 * fraction) else null, .target = ctl.target("download", "status") });
        const label = ui.div(c).wFull().maxH(68).scrollY();
        ui.text(c, caption, .{ .color = if (failed) ink.error_text else ink.sub, .size = 13, .wrap = true, .leading = 1.25 });
        label.end();
        if (running and total > 0) ui.progress(c, fraction, .fill);
        info.end();
        if (running) {
            if (ctl.button(c, "取消", .{ .target = ctl.target("download", "cancel") })) _ = try request(session, c.alloc(), "download.cancel", j.empty);
        } else if (theme.iconButton(c, "xmark", "收起结果", true)) d.hide_result = true;
    }

    /// Selecting an installed package takes the author to its local details.
    pub fn catalog(d: *Downloads, c: *ui.Context, session: *host.Session, width: f32, status: V) !?S {
        const a = c.alloc();
        const address = try j.str(status, "source");
        if (d.check_index and !d.busy) {
            d.check_index = false;
            if (session.repository.entries().len == 0 and address.len != 0) {
                try d.start(session, a, "repository.refresh", j.empty);
                c.animationFrame();
            }
        }
        // The frame owns the session. No index replacement happens until
        // the next pump, so scrolling needs no deep copy of the manifest.
        const packages = session.repository.entries();
        const ink = theme.palette(c);
        const pane = theme.surface(ui.div(c).wFull().grow().clip(), .panel, 8, null);
        defer pane.end();
        _ = pane.content.p(12).gap(10).clip();
        const search = ui.div(c).row().wFull().h(32).itemsCenter().gap(8);
        const field = ctl.fieldTarget(c, &d.search, "搜索仓库", "magnifyingglass", @min(320, width * 0.35), ctl.target("repository", "search"));
        if (theme.iconButton(c, "xmark", "清除搜索", d.search.text().len != 0)) d.search.clear();
        var filtered: std.ArrayList(V) = .empty;
        for (packages) |pkg| {
            if (library.searchFields(pkg, d.search.text(), j.str(pkg, "group") catch "")) try filtered.append(a, pkg);
        }
        ui.textf(c, ink.detail, "{d} 个包", .{filtered.items.len});
        const origin = ui.div(c).grow().clip().tooltip(address, .{});
        ui.text(c, if (d.editing_source) "地址已修改，刷新后可从新仓库下载" else "安装时自动补齐依赖，优先使用已启用的服务", ink.detail);
        origin.end();
        search.end();
        ctl.divider(c);
        if (filtered.items.len == 0) {
            const empty = ui.div(c).grow().wFull().center().gap(10);
            defer empty.end();
            ctl.tile(c, "shippingbox", 48, false);
            ui.text(c, if (packages.len != 0) "没有匹配的插件" else if (d.busy) "正在读取仓库…" else "没有可显示的插件", ink.title);
            if (packages.len == 0 and !d.busy) ui.text(c, "检查仓库地址或选择本地仓库，再点刷新", ink.detail);
            return null;
        }
        const region = ui.div(c).grow().wFull().clip();
        defer region.end();
        var rows = ui.list(c, .{ .count = filtered.items.len, .row_height = 76, .scroll_to = if (field.changed) 0 else null });
        defer rows.end();
        while (rows.next()) |i| {
            const pkg = filtered.items[i];
            const name = try j.str(pkg, "name");
            const digest = try j.str(pkg, "digest");
            const installed = session.library.find(name, digest) != null;
            const dependencies = try j.list(try j.field(pkg, "requires"));
            const deps = try a.alloc(S, dependencies.len);
            for (deps, dependencies) |*dep, item| dep.* = try j.text(item);
            const uses = try j.list(try j.field(pkg, "uses"));
            const desc = j.str(pkg, "description") catch "";
            const title = try j.str(pkg, "title");
            const revision = c.print("第 {d} 版", .{try j.number(try j.field(pkg, "release"))});
            ui.key(c, digest);
            const row = ui.div(c).wFull().h(76).row().itemsCenter().gap(12).px(6);
            defer row.end();
            ctl.tile(c, library.catalogSymbol(pkg), 38, false);
            const text = ui.div(c).grow().clip().gap(5).tooltip(desc, .{});
            const head = ui.div(c).wFull().row().itemsCenter().gap(10);
            ui.text(c, title, ink.body);
            ui.text(c, name, ink.detail);
            head.end();
            ui.text(c, desc, ink.detail);
            var repair: Repair = .ready;
            if (deps.len != 0 or uses.len != 0) {
                var labels: std.ArrayList(S) = .empty;
                if (deps.len != 0) try labels.append(a, c.print("依赖包  ·  {s}", .{try std.mem.join(a, "、", deps)}));
                if (uses.len != 0) {
                    const preset = try j.field(pkg, "installWith");
                    const names = try a.alloc(S, uses.len);
                    for (names, uses) |*label, service|
                        label.* = try d.serviceLabel(c, session, service.string, preset, &repair);
                    try labels.append(a, c.print("所需服务  ·  {s}", .{try std.mem.join(a, "、", names)}));
                }
                const all = try std.mem.join(a, "    ", labels.items);
                const hint = ui.div(c).wFull().clip().tooltip(all, .{});
                ui.text(c, all, ink.detail);
                hint.end();
            }
            text.end();
            const info = ui.div(c).w(84).gap(4).tooltip(digest, .{});
            ui.text(c, size(c, try j.number(try j.field(pkg, "bytes"))), ink.body);
            ui.text(c, revision, ink.detail);
            info.end();
            const locate = installed and repair != .missing;
            const target: ui.access.Target = .{ .id = c.print("download/{s}", .{name}), .scope = "download", .action = if (locate) "locate" else "install" };
            if (ctl.button(c, if (locate) "已安装" else if (installed) "补齐服务" else "下载安装", .{ .width = 108, .icon = if (locate) "checkmark" else "arrow.down.circle", .primary = !locate, .enabled = locate or (!d.busy and !d.editing_source), .target = target })) {
                if (locate) return name;
                try d.start(session, a, "download.start", try j.obj(a, .{ .plugin = j.string(name), .digest = j.string(digest) }));
                c.animationFrame();
            }
        }
        return null;
    }
};
