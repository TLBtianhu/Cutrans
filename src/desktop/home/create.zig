//! Choose what to make. Lists only packages that define a composition, by the
//! kind of result they produce. Libraries, formats and editors never appear
//! here, so nothing in this panel can turn out to be a dead end.
const std = @import("std");
const ui = @import("nanoui").ui;
const host = @import("session");
const ctl = @import("../controls.zig");
const T = @import("inspector").theme;
const library = @import("library.zig");
const j = host.j;
const S = j.S;
const V = j.V;

const Group = enum { image, audio, av, other };
const titles = [_]S{ "画面", "声音", "音画", "图层、分轨与数据" };
const family = 4;

fn groupOf(set: *const host.Modules, m: V) Group {
    const spec = set.format(j.str(m, "projection") catch return .other) orelse return .other;
    const kind = j.str(spec, "present") catch return .other;
    if (j.eq(kind, "image")) return .image;
    if (j.eq(kind, "audio")) return .audio;
    if (j.eq(kind, "av")) return .av;
    return .other;
}

fn closeness(title: S, query: S) u8 {
    const q = std.mem.trim(u8, query, &std.ascii.whitespace);
    if (q.len == 0) return 0;
    if (std.ascii.eqlIgnoreCase(title, q)) return 3;
    if (std.ascii.startsWithIgnoreCase(title, q)) return 2;
    return if (std.ascii.findIgnoreCase(title, q) != null) 1 else 0;
}

pub const Choice = struct { plugin: S, custom: bool = false };

pub const Create = struct {
    open: bool = false,
    query: ui.TextBuffer = .{},
    active: usize = 0,
    focus: bool = false,
    reveal: bool = false,
    ranked: bool = true,

    pub fn deinit(self: *Create) void {
        self.query.deinit();
    }

    pub fn show(self: *Create, c: *ui.Context) void {
        self.open = true;
        self.focus = true;
        self.active = 0;
        self.query.clear();
        c.changed = true;
    }

    fn close(self: *Create, c: *ui.Context) void {
        self.open = false;
        c.changed = true;
    }

    /// Returns a frame-owned choice. The caller creates it in its own space.
    pub fn draw(self: *Create, c: *ui.Context, set: *const host.Modules, mods: []const V) !?Choice {
        if (!self.open) return null;
        const ink = T.palette(c);
        const a = c.alloc();
        ui.key(c, "create");
        if (T.dismissModal(c)) {
            self.close(c);
            return null;
        }
        const width = @min(c.size.w - 48, 760);
        const height = @min(c.size.h - 60, 620);
        const card = ui.div(c).fixed().offset((c.size.w - width) / 2, (c.size.h - height) * 0.42).size(width, height).layer(9).occlude().shadowLg();
        const face = T.surface(card, .panel, 12, null);
        defer face.end();
        _ = face.content.clip();

        var found: std.ArrayList(struct { title: S, list: std.ArrayList(V) = .empty }) = .empty;
        for (titles) |title| try found.append(a, .{ .title = title });
        var total: usize = 0;
        for (mods) |m| {
            if (j.get(m, "schema") == null or !library.matches(m, self.query.text())) continue;
            try found.items[@backingInt(groupOf(set, m))].list.append(a, m);
            total += 1;
        }
        // Many packages that agree on one format of their own, such as sound
        // effects, are a family. Name it the way the format's package does.
        const rest = found.items[@backingInt(Group.other)].list;
        var single: std.ArrayList(V) = .empty;
        for (rest.items, 0..) |m, i| {
            const format = try j.str(m, "projection");
            var count: usize = 0;
            var first = i;
            for (rest.items, 0..) |other, k| if (j.eq(try j.str(other, "projection"), format)) {
                count += 1;
                first = @min(first, k);
            };
            const provider = set.manifest(format);
            if (count < family or provider == null) {
                try single.append(a, m);
            } else if (first == i) {
                var list: std.ArrayList(V) = .empty;
                for (rest.items) |other| if (j.eq(try j.str(other, "projection"), format)) try list.append(a, other);
                try found.append(a, .{ .title = try j.str(provider.?, "title"), .list = list });
            }
        }
        found.items[@backingInt(Group.other)].list = single;
        const order = try a.alloc(V, total);
        var n: usize = 0;
        for (found.items) |part| for (part.list.items) |m| {
            order[n] = m;
            n += 1;
        };
        if (!self.ranked) {
            // A name says what someone is after. A description that merely
            // mentions the word must not win the return key.
            self.ranked = true;
            self.active = 0;
            self.reveal = true;
            var best: u8 = 0;
            for (order, 0..) |m, i| {
                const score = closeness(try j.str(m, "title"), self.query.text());
                if (score > best) {
                    best = score;
                    self.active = i;
                }
            }
        }
        const two = width >= 560;
        if (total != 0) {
            const step: usize = if (two) 2 else 1;
            const before = self.active;
            if (c.input.key) |key| switch (key) {
                .down => self.active += step,
                .up => self.active -|= step,
                .page_down => self.active += 8,
                .page_up => self.active -|= 8,
                else => {},
            };
            self.active = @min(self.active, total - 1);
            if (before != self.active) {
                self.reveal = true;
                c.changed = true;
            }
        }

        var choice: ?Choice = null;
        {
            const head = ui.div(c).wFull().row().h(58).px(16).itemsCenter().gap(10);
            defer head.end();
            if (self.focus) self.query.focus();
            self.focus = false;
            const search = ctl.fieldTarget(c, &self.query, "想做什么？输入名称或用途", "magnifyingglass", null, ctl.target("create", "search"));
            if (search.changed) {
                self.ranked = false;
                c.changed = true;
            }
            if (search.submitted and total != 0) choice = .{ .plugin = try j.str(order[self.active], "name") };
            if (T.iconTarget(c, "xmark", "关闭", true, ctl.target("create", "close"))) self.close(c);
        }
        ctl.divider(c);
        if (total == 0) {
            const blank = ui.div(c).sizeFull().center().gap(10);
            defer blank.end();
            ctl.tile(c, "magnifyingglass", 46, false);
            ui.text(c, "没有找到", ink.title);
            ui.text(c, "换个说法，或到「插件」页安装更多", ink.detail);
            return null;
        }
        const area = ui.div(c).sizeFull().px(14).pt(12).pb(12).gap(8).scrollY();
        const scroll = c.node(area.index).id;
        const cell_h = 54;
        const gap = 8;
        const columns: usize = if (two) 2 else 1;
        const inner = width - 30;
        const cell_w = if (two) (inner - gap) / 2 else inner;
        var y: f32 = 12;
        var index: usize = 0;
        for (found.items) |part| {
            const list = part.list;
            if (list.items.len == 0) continue;
            const caption = ui.div(c).h(22).pt(4);
            ui.text(c, part.title, ink.detail);
            caption.end();
            y += 22 + gap;
            var i: usize = 0;
            while (i < list.items.len) {
                const line = ui.div(c).wFull().h(cell_h).row().gap(gap);
                defer line.end();
                for (0..columns) |_| {
                    if (i == list.items.len) break;
                    const m = list.items[i];
                    const on = index == self.active;
                    if (on and self.reveal) {
                        self.reveal = false;
                        const view = if (c.rects.get(scroll)) |r| r.h else height - 60;
                        const offset = ui.scrollOffset(c, scroll, .y);
                        if (y < offset) ui.setScrollOffset(c, scroll, .y, y - 34) else if (y + cell_h + 12 > offset + view)
                            ui.setScrollOffset(c, scroll, .y, y + cell_h + 12 - view);
                    }
                    if (try cell(c, set, m, cell_w, on)) choice = .{ .plugin = try j.str(m, "name") };
                    i += 1;
                    index += 1;
                }
                y += cell_h + gap;
            }
        }
        area.end();
        ctl.divider(c);
        const foot = ui.div(c).wFull().row().h(44).px(16).itemsCenter().gap(10);
        defer foot.end();
        ui.text(c, "↑ ↓ 选择，回车新建", ink.detail);
        ui.spacer(c);
        if (ctl.button(c, "带 JSON 参数新建…", .{ .target = ctl.target("composition", "custom") }))
            choice = .{ .plugin = try j.str(order[self.active], "name"), .custom = true };
        if (choice != null) self.close(c);
        return choice;
    }

    fn cell(c: *ui.Context, set: *const host.Modules, m: V, width: f32, on: bool) !bool {
        const ink = T.palette(c);
        const name = try j.str(m, "name");
        const title = try j.str(m, "title");
        const about = j.str(m, "description") catch "";
        ui.key(c, name);
        const box = ui.div(c).size(width, 54).control().tooltip(if (about.len != 0) about else name, .{});
        const it = c.interact(box.index, .{ .focusable = true });
        ui.access.describe(c, box.index, .{
            .role = .button,
            .label = title,
            .value = name,
            .selected = on,
            .hint = "新建这种合成",
            .target = .{ .id = c.print("plugin/{s}", .{name}), .scope = "create", .action = "createComposition" },
        });
        const face = T.surface(box, if (it.pressed) .pressed else if (on or it.hovered) .button else .clear, 8, it);
        defer face.end();
        _ = face.content.row().itemsCenter().px(9).gap(11).clip();
        ctl.tile(c, library.symbol(set, m), 34, on);
        const caption = ui.div(c).grow().gap(4).clip();
        defer caption.end();
        ui.text(c, title, T.tint(ink.number, ink.text));
        ui.text(c, if (about.len != 0) about else name, ink.detail);
        return it.clicked;
    }
};
