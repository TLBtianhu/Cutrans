//! Interactive example. All three panels come from the same JSON path.
//! The example uses the core's schema, patch and three-way merge; it keeps
//! history in memory so that launching it cannot touch any environment.
const std = @import("std");
const nui = @import("nanoui");
const ui = nui.ui;
const inspector = @import("inspector");
const theme = inspector.theme;
const schema = @import("session").schema;
const merge = @import("session").merge;
const V = std.json.Value;
const A = std.mem.Allocator;
const S = []const u8;

fn get(x: V, k: S) V {
    return x.object.get(k).?;
}

fn parse(a: A, raw: S) !V {
    return std.json.parseFromSliceLeaky(V, a, raw, .{ .allocate = .alloc_always });
}

const Document = struct {
    a: A,
    panel: inspector.Panel,
    opts: inspector.Options,
    history: std.ArrayList(V) = .empty,
    index: usize = 0,
    opened: i64 = 0,
    imported: S = "",
    preview_count: usize = 0,
    last_action: ?inspector.Action = null,
    reject_action: bool = false,

    fn init(a: A, value: V) !Document {
        const declaration = get(value, "schema");
        try schema.check(declaration);
        const first = try schema.normalize(a, declaration, get(value, "logic"));
        const raw_keys = get(value, "keys").array.items;
        const keys = try a.alloc(S, raw_keys.len);
        for (keys, raw_keys) |*out, v| out.* = v.string;
        var self = Document{
            .a = a,
            .panel = inspector.Panel.init(a),
            .opts = .{
                .id = get(value, "id").string,
                .title = get(declaration, "title").string,
                .icon = get(value, "icon").string,
                .schema = declaration,
                .logic = first,
                .revision = 0,
                .selection = .{ .path = get(value, "path").string, .keys = keys },
            },
        };
        try self.history.append(a, first);
        return self;
    }

    fn update(self: *Document, index: usize) void {
        self.index = index;
        self.opts.logic = self.history.items[index];
        self.opts.revision = index;
        self.opts.can_undo = index != 0;
        self.opts.can_redo = index + 1 < self.history.items.len;
    }

    fn commit(self: *Document, change: inspector.Change) !void {
        const base = self.history.items[change.revision];
        const proposed = try schema.normalize(self.a, self.opts.schema, try merge.patch(self.a, base, change.patches));
        const joined = try merge.merge(self.a, self.opts.schema, base, proposed, self.opts.logic);
        if (merge.equal(joined, self.opts.logic)) return;
        const normalized = try schema.normalize(self.a, self.opts.schema, joined);
        // Copy strings borrowed from the frame before appending a snapshot.
        const snapshot = try parse(self.a, try std.json.Stringify.valueAlloc(self.a, normalized, .{}));
        self.history.shrinkRetainingCapacity(self.index + 1);
        try self.history.append(self.a, snapshot);
        self.update(self.index + 1);
    }

    fn draw(self: *Document, c: *ui.Context) !void {
        const event = self.panel.show(c, self.opts) catch |err| switch (err) {
            error.MissingTarget => {
                self.opts.selection = .{};
                c.changed = true;
                return;
            },
            else => return err,
        };
        switch (event) {
            .none, .cancel => {},
            .open => |source| self.opened = source.id,
            .stage => |name| self.imported = try self.a.dupe(u8, name),
            .import => |job| self.imported = try self.a.dupe(u8, job.path orelse "chooser"),
            .select => |s| {
                const keys = try self.a.alloc(S, s.keys.len);
                for (keys, s.keys) |*out, k| out.* = try self.a.dupe(u8, k);
                self.opts.selection = .{ .path = try self.a.dupe(u8, s.path), .keys = keys };
            },
            .preview => self.preview_count += 1,
            .action => |act| {
                if (self.reject_action) {
                    if (!self.panel.restoreInput()) return error.NoSubmittedDraft;
                } else self.last_action = .{
                    .revision = act.revision,
                    .name = try self.a.dupe(u8, act.name),
                    .args = try parse(self.a, try std.json.Stringify.valueAlloc(self.a, act.args, .{})),
                };
            },
            .commit => |change| self.commit(change) catch |err| {
                if (err != error.Conflict or !self.panel.restoreInput()) return err;
            },
            .undo => self.update(self.index - 1),
            .redo => self.update(self.index + 1),
        }
    }
};

const Board = struct {
    docs: [3]Document = undefined,
    chosen: usize = 0,
    failure: ?anyerror = null,

    fn init(a: A) !Board {
        var board = Board{};
        const data = try parse(a, @embedFile("panels.json"));
        for (&board.docs, data.array.items) |*doc, spec| doc.* = try Document.init(a, spec);
        return board;
    }

    fn layouts(self: *Board, a: A) !void {
        const specs = try parse(a, @embedFile("layouts.json"));
        for (&self.docs, specs.array.items) |*doc, spec| {
            doc.opts.layout = get(spec, "ui");
            doc.opts.actions = get(spec, "actions");
        }
    }

    fn deinit(self: *Board) void {
        for (&self.docs) |*doc| doc.panel.deinit();
    }

    fn view(self: *Board, c: *ui.Context) void {
        const colors = theme.palette(c);
        const wide = c.size.w >= 920;
        const pad: f32 = if (wide) 16 else 8;
        const page = ui.div(c).sizeFull().bg(colors.dark).px(pad);
        defer page.end();
        const head = ui.div(c).row().wFull().h(50).itemsCenter().gap(10);
        if (wide) {
            ui.icon(c, "slider.horizontal.3", .{ .size = 17, .color = colors.accent });
            ui.text(c, "Cutrans", colors.title);
            ui.div(c).w(1).h(15).bg(colors.quiet.alpha(0.34)).end();
            ui.text(c, "属性检查器", colors.body);
            ui.spacer(c);
            ui.text(c, "Shift + 单击多选", colors.detail);
        } else {
            for (&self.docs, 0..) |*doc, i| {
                const button = ui.div(c).grow().h(30).control();
                const it = c.interact(button.index, .{ .focusable = true });
                const on = self.chosen == i;
                c.addA11y(button.index, .tab, doc.opts.title, "", on, true);
                const tab = theme.surface(button, if (on) .active else .clear, 6, it);
                _ = tab.content.center().clip();
                ui.text(c, doc.opts.title, theme.tint(colors.detail, if (on) colors.active_text else colors.quiet));
                tab.end();
                if (it.clicked) {
                    self.docs[self.chosen].panel.cancel();
                    self.chosen = i;
                    c.changed = true;
                }
            }
        }
        head.end();
        const main_area = ui.div(c).row().sizeFull().gap(14);
        for (&self.docs, 0..) |*doc, i| {
            if (!wide and i != self.chosen) continue;
            ui.key(c, doc.opts.id);
            const column = ui.div(c).sizeFull();
            defer column.end();
            doc.draw(c) catch |err| {
                self.failure = err;
            };
        }
        main_area.end();
        const foot = ui.div(c).row().h(40).wFull().itemsCenter().gap(14).clip();
        defer foot.end();
        if (self.failure) |err| {
            ui.text(c, @errorName(err), theme.tint(colors.body, colors.selected));
            return;
        }
        for (&self.docs) |*doc| {
            if (doc.last_action) |action| {
                const params = std.json.Stringify.valueAlloc(c.alloc(), action.args, .{}) catch return;
                ui.textf(c, colors.detail, "收到动作  {s}  {s}", .{ action.name, params });
                return;
            }
        }
        ui.text(c, "拖动调值", colors.detail);
        ui.text(c, "Shift 微调", colors.detail);
        ui.text(c, "单击输入", colors.detail);
        if (c.size.w > 420) ui.text(c, "Esc 取消", colors.detail);
        if (wide) {
            ui.spacer(c);
            ui.div(c).size(2.5, 12).rounded(1).bg(colors.selected).end();
            ui.text(c, "偏离复位值", colors.detail);
        }
    }
};

pub fn main(init: std.process.Init) !void {
    var board = try Board.init(init.arena.allocator());
    defer board.deinit();
    for (try init.minimal.args.toSlice(init.arena.allocator())) |arg| {
        if (std.mem.eql(u8, arg, "--layouts")) try board.layouts(init.arena.allocator());
    }
    const app = try nui.App.create(init, .{ .name = "Cutrans Panels" });
    defer app.destroy();
    const win = try app.newWindow(.{
        .title = "Cutrans · 属性检查器",
        .width = 1140,
        .height = 650,
        .content = .{ .view = .init(&board, Board.view) },
    });
    if (app.flags.hidden) {
        const s = win.surface.?;
        s.frame();
        s.frame();
        if (board.failure) |err| return err;
        if (s.ctx.focusable_ids.items.len + s.ctx.last_focusable_ids.items.len == 0) return error.NoControls;
        const id = for (s.ctx.a11y_items.items) |item| {
            if (item.adjustable and std.mem.eql(u8, item.label, "增益")) break item.id;
        } else return error.NoGainControl;
        s.ctx.a11yStep(id, 1);
        s.frame();
        if (board.failure) |err| return err;
        const gain = &board.docs[1];
        const value = try merge.at(gain.a, gain.opts.logic, "/channels/@lead/gain");
        if (gain.index != 1 or !merge.equal(value, .{ .float = -3.25 })) return error.FailedAdjustment;
        std.debug.print("Hidden NanoUI window ready. {d} nodes. Accessibility increment changed gain from -3.5 to -3.25 dB.\n", .{s.ctx.nodes.items.len});
        return;
    }
    try app.run();
}

const T = std.testing;
fn explainNothing(_: *anyopaque, _: *ui.Context, err: anyerror) S {
    return @errorName(err);
}

fn setup(board: *Board, t: *ui.Tester) !void {
    try t.init(T.allocator, .init(board, Board.view), .{ .width = 1140, .height = 650, .dark = true });
    errdefer t.deinit();
    t.settle(0.2);
    if (board.failure) |err| return err;
}

test "runtime layouts from three live schemas" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    if (std.c.getenv("CUTRANS_PROOF_DIR")) |dir| {
        try t.screenshot(try arena.allocator().print("{s}/inspectors.png", .{std.mem.span(dir)}));
    }
    try T.expect(t.hasText("多值") and t.hasText("总线 A") and t.hasText("左对齐"));
}

fn at(t: *ui.Tester, label: S) !ui.Point {
    const r = t.findText(label) orelse return error.MissingLabel;
    return .{ .x = r.x + r.w / 2, .y = r.y + r.h / 2 };
}

fn clickControl(t: *ui.Tester, label: S, index: usize) !void {
    var n: usize = 0;
    for (t.ctx.a11y_items.items) |item| {
        if (std.mem.eql(u8, label, item.label)) {
            if (n == index) {
                const r = t.ctx.nodes.items[item.node_index].rect;
                t.click(r.x + r.w / 2, r.y + r.h / 2);
                return;
            }
            n += 1;
        }
    }
    return error.MissingControl;
}

fn expectValue(d: *Document, path: S, expected: V) !void {
    const actual = try merge.at(d.a, d.opts.logic, path);
    try T.expect(merge.equal(actual, expected));
}

// Sample the painted face away from its caption. A raised button catches
// the light at its upper edge. Depressing it should invert that slope.
fn buttonLight(t: *ui.Tester, r: ui.Rect) ![2]u16 {
    const pixels = try t.render(T.allocator);
    defer pixels.deinit(T.allocator);
    const x: usize = @intFromFloat((r.x + 16) * t.scale);
    var light: [2]u16 = undefined;
    for (&light, [_]f32{ r.y + 3, r.y + r.h - 3 }) |*out, y| {
        const row: usize = @intFromFloat(y * t.scale);
        const bgra = pixels.bytes[(row * pixels.width + x) * 4 ..][0..4];
        out.* = @as(u16, bgra[0]) + bgra[1] + bgra[2];
    }
    return light;
}

test "theme follows the window and preserves layout, button feedback and an uncommitted edit" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try Board.init(a);
    defer board.deinit();
    try board.layouts(a);
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    const gain = try at(&t, "-3.5");
    for ([_]ui.Theme{ .dark_theme, .light }) |appearance| {
        t.theme = appearance;
        t.moveTo(1, 1);
        t.settle(0.35);
        try T.expectEqual(gain, try at(&t, "-3.5"));
        const r = for (t.ctx.a11y_items.items) |item| {
            if (std.mem.eql(u8, item.label, "移调归零")) break t.ctx.nodes.items[item.node_index].rect;
        } else return error.MissingControl;
        const normal = try buttonLight(&t, r);
        try T.expect(normal[0] > normal[1]);
        try T.expectEqual(appearance.dark, normal[0] < 384);
        if (!appearance.dark) {
            if (std.c.getenv("CUTRANS_PROOF_DIR")) |dir| {
                try t.screenshot(try a.print("{s}/layouts-light.png", .{std.mem.span(dir)}));
            }
        }
        const x = r.x + r.w / 2;
        const y = r.y + r.h / 2;
        t.moveTo(x, y);
        t.settle(0.35);
        const hot = try buttonLight(&t, r);
        try T.expect(hot[0] != normal[0]);
        t.down(x, y);
        const down = try buttonLight(&t, r);
        try T.expect(down[0] < down[1]);
        t.move(1, 1);
        t.up();
        try T.expect(board.docs[0].last_action == null);
    }
    t.click(gain.x, gain.y);
    t.typeText("-7.25");
    t.theme = .dark_theme;
    t.settle(0.35);
    const mix = &board.docs[1];
    try T.expectEqualStrings("-7.25", mix.panel.input.text());
    try T.expect(mix.panel.editing() and mix.index == 0);
    if (std.c.getenv("CUTRANS_PROOF_DIR")) |dir| {
        try t.screenshot(try a.print("{s}/editing.png", .{std.mem.span(dir)}));
    }
    t.key(.escape);
    try T.expect(!mix.panel.editing() and mix.index == 0);
    if (board.failure) |err| return err;
}

test "348 point inspector keeps twin knob readouts and keyboard focus visible at 1x" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try Board.init(a);
    defer board.deinit();
    try board.layouts(a);
    board.chosen = 1;
    var t: ui.Tester = undefined;
    // Board wraps the inspector in eight points of padding per side.
    try t.init(T.allocator, .init(&board, Board.view), .{ .width = 364, .height = 660, .scale = 1, .dark = true });
    defer t.deinit();
    t.settle(0.35);
    const reset_button = for (t.ctx.a11y_items.items) |item| {
        if (std.mem.eql(u8, item.label, "复位混响发送")) break item.id;
    } else return error.MissingControl;
    for (0..t.ctx.last_focusable_ids.items.len) |_| {
        t.key(.tab);
        if (t.ctx.focus == reset_button) break;
    }
    t.settle(0.35);
    try T.expect(t.ctx.focus == reset_button and t.ctx.focus_indicated);
    const ring = for (t.ctx.nodes.items) |node| {
        if (node.id == reset_button) break node.style.border;
    } else null;
    try T.expectEqual(theme.palette(&t.ctx).accent, ring orelse return error.MissingFocusRing);
    const value = t.findText("-12.0") orelse return error.MissingLabel;
    const reset = for (t.ctx.a11y_items.items) |item| {
        if (std.mem.eql(u8, item.label, "复位混响发送")) break t.ctx.nodes.items[item.node_index].rect;
    } else return error.MissingControl;
    const unit = for (t.ctx.nodes.items) |node| {
        if (node.content != .text or !std.mem.eql(u8, node.content.text.str, "dB")) continue;
        if (node.rect.y >= reset.y and node.rect.y < reset.y + reset.h) break node.rect;
    } else return error.MissingLabel;
    try T.expect(value.x + value.w < unit.x and unit.x + unit.w < reset.x);
    if (std.c.getenv("CUTRANS_PROOF_DIR")) |dir| {
        try t.screenshot(try a.print("{s}/narrow.png", .{std.mem.span(dir)}));
    }
    if (board.failure) |err| return err;
}

test "multi-edit drag previews once per move, commits once, undo and typed replacement" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    const d = &board.docs[0];
    const p = try at(&t, "多值");
    t.down(p.x, p.y);
    t.move(p.x + 4, p.y);
    t.move(p.x + 10, p.y);
    try T.expectEqual(2, d.preview_count);
    try T.expectEqual(0, d.index);
    try T.expect(t.containsText("-1.0 … +4.0"));
    t.up();
    if (board.failure) |err| return err;
    try T.expectEqual(1, d.index);
    try expectValue(d, "/notes/@n1/transpose", .{ .integer = -1 });
    try expectValue(d, "/notes/@n3/transpose", .{ .integer = 4 });
    try clickControl(&t, "撤销", 0);
    try T.expectEqual(0, d.index);
    try expectValue(d, "/notes/@n1/transpose", .{ .integer = -2 });
    try expectValue(d, "/notes/@n3/transpose", .{ .integer = 3 });
    t.click(p.x, p.y);
    t.typeText("1");
    t.key(.enter);
    if (board.failure) |err| return err;
    try T.expectEqual(1, d.index);
    try expectValue(d, "/notes/@n1/transpose", .{ .integer = 1 });
    try expectValue(d, "/notes/@n3/transpose", .{ .integer = 1 });
    try clickControl(&t, "撤销", 0);
    try T.expectEqual(0, d.index);
    try clickControl(&t, "重做", 0);
    try T.expectEqual(1, d.index);
    try clickControl(&t, "复位移调", 0);
    try expectValue(d, "/notes/@n1/transpose", .{ .integer = 0 });
    try expectValue(d, "/notes/@n3/transpose", .{ .integer = 0 });
}

test "shift precision during drag, cancellation, focus loss and release outside" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    const d = &board.docs[1];
    const p = try at(&t, "-3.5");
    t.down(p.x, p.y);
    t.move(p.x + 4, p.y);
    t.setMods(.{ .shift = true });
    t.move(p.x + 44, p.y);
    t.up();
    try expectValue(d, "/channels/@lead/gain", .{ .float = -1.5 });
    t.setMods(.{});
    t.down(p.x, p.y);
    t.move(p.x + 100, p.y);
    t.key(.escape);
    t.up();
    try T.expectEqual(1, d.index);
    t.down(p.x, p.y);
    t.move(p.x - 14, p.y);
    t.ctx.window_focused = false;
    t.frame();
    t.up();
    t.ctx.window_focused = true;
    try T.expectEqual(1, d.index);
    t.drag(p.x, p.y, t.size.w + 200, p.y);
    try expectValue(d, "/channels/@lead/gain", .{ .integer = 12 });
    try T.expectEqual(2, d.index);
}

test "list selection, toggle and enum have distinct transactions" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    const d = &board.docs[2];
    try t.clickText("双语译文");
    t.setMods(.{ .shift = true });
    try t.clickText("主歌词");
    t.setMods(.{});
    try T.expectEqual(0, d.index);
    try T.expectEqual(2, d.opts.selection.keys.len);
    try t.clickText("右对齐");
    try T.expectEqual(1, d.index);
    try expectValue(d, "/styles/@lyrics/align", .{ .string = "右对齐" });
    try expectValue(d, "/styles/@translation/align", .{ .string = "右对齐" });
    try clickControl(&t, "投影", 0);
    try T.expectEqual(2, d.index);
    try expectValue(d, "/styles/@lyrics/shadow", .{ .bool = false });
    try expectValue(d, "/styles/@translation/shadow", .{ .bool = false });
}

test "narrow panel lays out number and unit and can scroll to the last control" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    t.resize(248, 420);
    t.settle(0.2);
    if (std.c.getenv("CUTRANS_PROOF_DIR")) |dir| {
        try t.screenshot(try arena.allocator().print("{s}/compact.png", .{std.mem.span(dir)}));
    }
    const label = t.findText("移调").?;
    const value = t.findText("多值").?;
    const unit = t.findText("半音").?;
    try T.expect(label.x + label.w <= value.x and value.x + value.w < unit.x and unit.x + unit.w < t.size.w - 10);
    t.scroll(value.x, value.y, -500);
    t.settle(0.1);
    const last = try at(&t, "颤音");
    try T.expect(last.y < t.size.h - 40);
    try clickControl(&t, "颤音", 0);
    try expectValue(&board.docs[0], "/notes/@n1/vibrato", .{ .bool = false });
}

test "a second writer moves the notes between pointer down and up" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    const d = &board.docs[0];
    const p = try at(&t, "多值");
    t.down(p.x, p.y);
    t.move(p.x + 10, p.y);
    const reordered = try merge.patch(d.a, d.opts.logic, .{ .array = std.json.Array.init(d.a) });
    const notes = get(reordered, "notes").array.items;
    std.mem.reverse(V, notes);
    try d.history.append(d.a, reordered);
    d.update(1);
    t.frame();
    t.up();
    if (board.failure) |err| return err;
    try T.expectEqual(2, d.index);
    try T.expectEqualStrings("n4", get(get(d.opts.logic, "notes").array.items[0], "$id").string);
    try expectValue(d, "/notes/@n1/transpose", .{ .integer = -1 });
    try expectValue(d, "/notes/@n3/transpose", .{ .integer = 4 });
    try expectValue(d, "/notes/@n4/transpose", .{ .integer = 0 });
    try expectValue(d, "/notes/@n2/transpose", .{ .integer = 0 });
    try clickControl(&t, "撤销", 0);
    try T.expect(merge.equal(d.opts.logic, reordered));
}

test "runtime add, remove and reorder preserve text editing by field key" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    const d = &board.docs[1];
    try t.clickText("-3.5");
    t.typeText("-9");
    const focus = t.ctx.focus;
    try T.expect(focus != 0);
    const items = get(get(get(d.opts.schema, "fields"), "channels"), "items");
    const fields = get(items, "fields");
    var reordered: V = .{ .object = .empty };
    for ([_]S{ "name", "pan", "send", "gain", "mute", "route" }) |name| try reordered.object.put(d.a, name, get(fields, name));
    try reordered.object.put(d.a, "power", try parse(d.a,
        \\{"type":"boolean","title":"供电","default":true}
    ));
    var channel_items = items;
    try channel_items.object.put(d.a, "fields", reordered);
    try schema.check(d.opts.schema);
    d.opts.logic = try schema.normalize(d.a, d.opts.schema, try merge.patch(d.a, d.opts.logic, try parse(d.a,
        \\[{"op":"remove","path":"/channels/@lead/solo"},{"op":"remove","path":"/channels/@double/solo"},{"op":"remove","path":"/channels/@piano/solo"},{"op":"remove","path":"/channels/@room/solo"}]
    )));
    d.history.items[d.index] = d.opts.logic;
    t.frame();
    if (board.failure) |err| return err;
    try T.expect(t.hasText("供电") and !t.hasText("独奏"));
    try T.expect((try at(&t, "增益")).y > (try at(&t, "声像")).y);
    try T.expectEqual(focus, t.ctx.focus);
    t.key(.enter);
    try expectValue(d, "/channels/@lead/gain", .{ .integer = -9 });
    try expectValue(d, "/channels/@lead/pan", .{ .integer = 0 });
}

test "invalid text survives Enter, Esc discards and changed selection cannot redirect a gesture" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    const d = &board.docs[0];
    const p = try at(&t, "多值");
    t.click(p.x, p.y);
    t.typeText("45");
    t.key(.enter);
    try T.expect(t.hasText("超出参数范围，请重新输入"));
    try T.expectEqualStrings("45", d.panel.input.text());
    t.key(.escape);
    try T.expectEqual(0, d.index);
    t.down(p.x, p.y);
    t.move(p.x + 20, p.y);
    d.opts.selection.keys = &.{"n2"};
    t.frame();
    t.up();
    try T.expect(!d.panel.editing());
    try T.expectEqual(0, d.index);
    try expectValue(d, "/notes/@n2/transpose", .{ .integer = 0 });
}

test "a clipped custom slot shares selection without modifying any document" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    const Roll = struct {
        fn draw(_: *anyopaque, c: *ui.Context, selection: inspector.Selection) !?inspector.Selection {
            const colors = theme.palette(c);
            const label = if (selection.contains("n2")) "D4 已选" else "选中 D4";
            const body = ui.div(c).sizeFull().row().itemsCenter().px(16).gap(10);
            defer body.end();
            const button = ui.div(c).size(70, 24).center().rounded(5).bg(colors.dark);
            const it = c.interact(button.index, .{ .focusable = true });
            ui.text(c, label, colors.detail);
            button.end();
            const cv = ui.canvas(c, .{ .height = .fill, .width = .fill });
            for ([_]S{ "n1", "n2", "n3", "n4" }, 0..) |key, i| {
                const x: f32 = @floatFromInt(i);
                cv.rect(.{ .x = x * 34, .y = 8 + x * 3, .w = 31, .h = 5 }, if (selection.contains(key)) colors.selected else colors.quiet, 2);
            }
            if (it.clicked) return try selection.pick(c.alloc(), "/notes", "n2", false);
            return null;
        }
    };
    const d = &board.docs[0];
    d.opts.slot = .{ .height = 32, .ptr = d, .draw = Roll.draw };
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    try t.clickText("选中 D4");
    try T.expect(d.opts.selection.contains("n2") and !d.opts.selection.contains("n1"));
    try T.expect(t.hasText("D4 已选") and !t.hasText("多值"));
    try t.clickText("E4     风");
    try T.expect(t.hasText("选中 D4") and !t.hasText("D4 已选"));
    try T.expectEqual(0, d.index);
}

test "tab focus, keyboard adjustment and virtual form with 300 fields" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try Board.init(a);
    defer board.deinit();
    const d = &board.docs[0];
    var fields: V = .{ .object = .empty };
    for (0..300) |i| {
        const spec = try parse(a, try a.print("{{\"type\":\"integer\",\"title\":\"参数 {d}\"}}", .{i}));
        try fields.object.put(a, try a.print("param{d}", .{i}), spec);
    }
    d.opts.selection = .{};
    d.opts.schema = .{ .object = .empty };
    try d.opts.schema.object.put(a, "type", .{ .string = "object" });
    try d.opts.schema.object.put(a, "fields", fields);
    try schema.check(d.opts.schema);
    d.opts.logic = try schema.normalize(a, d.opts.schema, null);
    d.history.items[0] = d.opts.logic;
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    t.resize(300, 470);
    t.settle(0.2);
    try T.expect(t.hasText("参数 0") and !t.hasText("参数 299"));
    try T.expect(t.ctx.last_focusable_ids.items.len < 24);
    // Three panel tabs precede the first editable field at this width.
    for (0..4) |_| t.key(.tab);
    t.key(.up);
    try expectValue(d, "/param0", .{ .integer = 1 });
    try T.expectEqual(1, d.index);
    t.scroll(140, 200, -15000);
    t.settle(0.2);
    try T.expect(!t.hasText("参数 0") and t.hasText("参数 299"));
    const last = try at(&t, "参数 299");
    try T.expect(last.y < t.size.h - 40);
    try clickControl(&t, "参数 299", 0);
    t.typeText("72");
    t.key(.enter);
    try expectValue(d, "/param299", .{ .integer = 72 });
    try expectValue(d, "/param0", .{ .integer = 1 });
}

test "composition controls stay separate from multi-edit controls, including empty selection" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try Board.init(a);
    defer board.deinit();
    const d = &board.docs[0];
    var fields = get(d.opts.schema, "fields");
    try fields.object.put(a, "tempo", try parse(a,
        \\{"type":"integer","title":"速度","unit":"BPM","default":120,"min":30,"max":240}
    ));
    try d.opts.schema.object.put(a, "fields", fields);
    try schema.check(d.opts.schema);
    d.opts.logic = try schema.normalize(a, d.opts.schema, d.opts.logic);
    d.history.items[0] = d.opts.logic;
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    t.resize(430, 728);
    t.settle(0.2);
    const root_title = try at(&t, "合成参数");
    const tempo = try at(&t, "120");
    const selected_title = try at(&t, "批量编辑");
    const value = try at(&t, "多值");
    try T.expect(root_title.y < tempo.y and tempo.y < selected_title.y and selected_title.y < value.y);
    if (std.c.getenv("CUTRANS_PROOF_DIR")) |dir| {
        try t.screenshot(try a.print("{s}/groups.png", .{std.mem.span(dir)}));
    }
    t.drag(tempo.x, tempo.y, tempo.x + 10, tempo.y);
    try T.expectEqual(1, d.index);
    try expectValue(d, "/tempo", .{ .integer = 130 });
    try T.expect(merge.equal(get(d.opts.logic, "notes"), get(d.history.items[0], "notes")));
    t.drag(value.x, value.y, value.x + 10, value.y);
    try T.expectEqual(2, d.index);
    try expectValue(d, "/tempo", .{ .integer = 130 });
    try expectValue(d, "/notes/@n1/transpose", .{ .integer = -1 });
    try expectValue(d, "/notes/@n3/transpose", .{ .integer = 4 });
    try t.clickText("E4     风");
    try T.expect(t.hasText("所选项参数") and t.hasText("合成参数"));
    t.setMods(.{ .shift = true });
    // The text field now displays the same name as its source row.
    try clickControl(&t, "E4     风", 0);
    t.setMods(.{});
    try T.expect(!t.hasText("所选项参数") and !t.hasText("移调") and t.hasText("合成参数") and t.hasText("130"));
    try T.expectEqual(2, d.index);
}

test "a rejected commit preserves the typed number without rebasing onto another writer's revision" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    const d = &board.docs[1];
    try t.clickText("-3.5");
    t.typeText("-7.75");
    const concurrent = try merge.patch(d.a, d.opts.logic, try parse(d.a,
        \\[{"op":"replace","path":"/channels/@lead/gain","value":-6}]
    ));
    try d.history.append(d.a, concurrent);
    d.update(1);
    t.key(.enter);
    t.frame();
    if (board.failure) |err| return err;
    try T.expect(d.panel.editing() and t.hasText("提交未通过，输入已保留"));
    try T.expectEqualStrings("-7.75", d.panel.input.text());
    t.key(.enter);
    try T.expectEqual(1, d.index);
    try expectValue(d, "/channels/@lead/gain", .{ .integer = -6 });
    t.key(.escape);
    try t.clickText("-6.0");
    t.typeText("-7.75");
    t.key(.enter);
    try T.expectEqual(2, d.index);
    try expectValue(d, "/channels/@lead/gain", .{ .float = -7.75 });
}

test "authored layout groups, field controls, menu, stable selection and explicit action args" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try Board.init(a);
    defer board.deinit();
    try board.layouts(a);
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    if (std.c.getenv("CUTRANS_PROOF_DIR")) |dir| {
        try t.screenshot(try a.print("{s}/layouts.png", .{std.mem.span(dir)}));
    }
    try T.expect(!t.hasText("不透明度"));
    try t.clickText("外观");
    try T.expect(t.hasText("不透明度"));
    try t.clickText("外观");
    try T.expect(!t.hasText("不透明度"));
    const notes = &board.docs[0];
    const mix = &board.docs[1];
    const subtitle = &board.docs[2];
    const knob = try at(&t, "多值");
    t.drag(knob.x, knob.y, knob.x, knob.y - 10);
    try expectValue(notes, "/notes/@n1/transpose", .{ .integer = -1 });
    try expectValue(notes, "/notes/@n3/transpose", .{ .integer = 4 });
    const slider = try at(&t, "-3.5");
    t.drag(slider.x, slider.y, slider.x + 10, slider.y);
    try expectValue(mix, "/channels/@lead/gain", .{ .integer = -1 });
    try t.clickText("主输出");
    try T.expect(t.hasText("总线 B"));
    try t.clickText("总线 B");
    try expectValue(mix, "/channels/@lead/route", .{ .string = "总线 B" });
    try clickControl(&t, "名称", 0);
    t.typeText("主字幕");
    t.key(.enter);
    try expectValue(subtitle, "/styles/@lyrics/name", .{ .string = "主字幕" });
    try t.clickText("移调归零");
    try T.expectEqualStrings("center", notes.last_action.?.name);
    try T.expectEqual(1, notes.last_action.?.revision);
    try T.expectEqual(0, get(notes.last_action.?.args, "semitones").integer);
    // The host's editor menu owns this switch. It must not lose the layout.
    notes.panel.automatic = true;
    t.settle(0.2);
    try T.expect(t.hasText("滑音时长"));
    notes.panel.automatic = false;
    t.settle(0.2);
    try T.expect(!t.hasText("滑音时长"));
    if (board.failure) |err| return err;
}

test "automatic action form holds its own input and local selection without modifying the work" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try Board.init(a);
    defer board.deinit();
    try board.layouts(a);
    const mix = &board.docs[1];
    mix.opts.layout = null;
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    t.resize(1140, 730);
    t.settle(0.2);
    try t.clickText("复制通道");
    if (board.failure) |err| return err;
    try t.clickText("请选择");
    try t.clickText("和声");
    try t.clickText("-1.50");
    t.typeText("-9");
    t.key(.enter);
    if (board.failure) |err| return err;
    try T.expectEqual(0, mix.index);
    try T.expect(mix.last_action == null);
    try t.clickText("执行");
    try T.expectEqualStrings("copy", mix.last_action.?.name);
    try T.expectEqualStrings("double", get(mix.last_action.?.args, "source").string);
    try T.expectEqual(-9, get(mix.last_action.?.args, "gain").integer);
    try T.expectEqual(0, mix.index);
}

test "a canvas receives its own clipped rectangle and editor identifier" {
    const Probe = struct {
        called: usize = 0,
        node: u32 = 0,
        w: f32 = 0,
        h: f32 = 0,
        fn draw(ptr: *anyopaque, c: *ui.Context, editor: S, width: f32, height: f32, _: ?inspector.Canvas.Target, _: S) !void {
            const colors = theme.palette(c);
            const self: *@This() = @ptrCast(@alignCast(ptr));
            try T.expectEqualStrings("other.author/main", editor);
            const region = ui.div(c).sizeFull().clip();
            defer region.end();
            self.node = region.index;
            const cv = ui.canvas(c, .{ .width = .fill, .height = .fill });
            cv.rect(.{ .x = 0, .y = 0, .w = width * 2, .h = height * 2 }, colors.accent, 0);
            self.called += 1;
            self.w = width;
            self.h = height;
        }
    };
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var probe = Probe{};
    const d = &board.docs[0];
    d.opts.canvas = .{ .ptr = &probe, .draw = Probe.draw, .explain = explainNothing };
    d.opts.layout = try parse(arena.allocator(),
        \\{"kind":"column","children":[{"kind":"canvas","editor":"other.author/main","height":110},{"kind":"field","path":"/notes/@n1/transpose","control":"number"}]}
    );
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    try T.expect(probe.called > 0 and probe.w > 290 and probe.w < 350 and probe.h == 110);
    try T.expect((try at(&t, "移调")).y > probe.h);
    try t.clickText("-2.0");
    t.typeText("5");
    t.key(.enter);
    try expectValue(d, "/notes/@n1/transpose", .{ .integer = 5 });
    try expectValue(d, "/notes/@n3/transpose", .{ .integer = 3 });
    // Edge controls of the editor must still be reachable when its parent
    // adds a button for opening that same editor on the stage.
    const full_width = t.ctx.nodes.items[probe.node].rect.w;
    d.opts.can_open = true;
    t.settle(0.1);
    const rect = t.ctx.nodes.items[probe.node].rect;
    try T.expect(full_width - rect.w >= 26);
    for (t.ctx.a11y_items.items) |item| {
        const target = item.target orelse continue;
        if (!std.mem.eql(u8, target.id, "canvas/other.author/main")) continue;
        try T.expect(rect.x + rect.w <= t.ctx.nodes.items[item.node_index].rect.x);
        break;
    } else return error.MissingStageButton;
    try t.activateId("canvas/other.author/main");
    try T.expectEqualStrings("other.author/main", d.imported);
}

test "list edits retain keys and move the selected batch in a single revision" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    const d = &board.docs[0];
    try clickControl(&t, "下移", 0);
    try T.expectEqual(1, d.index);
    try T.expectEqualStrings("n1", get(get(d.opts.logic, "notes").array.items[1], "$id").string);
    try T.expectEqualStrings("n3", get(get(d.opts.logic, "notes").array.items[3], "$id").string);
    try clickControl(&t, "上移", 0);
    try T.expectEqual(2, d.index);
    try T.expect(merge.equal(d.opts.logic, d.history.items[0]));
    try clickControl(&t, "添加", 0);
    if (board.failure) |err| return err;
    try T.expectEqual(5, get(d.opts.logic, "notes").array.items.len);
    // Work continues on the new row. Taking it away again is one click and
    // never reaches the rows that were selected before.
    const added = get(get(d.opts.logic, "notes").array.items[4], "$id").string;
    t.settle(0.1);
    try T.expectEqual(1, d.opts.selection.keys.len);
    try T.expectEqualStrings(added, d.opts.selection.keys[0]);
    try clickControl(&t, "移除", 0);
    try T.expect(merge.equal(d.opts.logic, d.history.items[0]));
    d.opts.selection = .{ .path = "/notes", .keys = &.{ "n1", "n3" } };
    t.settle(0.1);
    try clickControl(&t, "移除", 0);
    try T.expectEqual(2, get(d.opts.logic, "notes").array.items.len);
}

test "keyboard list navigation and menu confirm or cancel" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    try board.layouts(arena.allocator());
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    const d = &board.docs[1];
    try t.clickText("主唱");
    t.key(.down);
    try T.expect(d.opts.selection.contains("double"));
    t.key(.down);
    try T.expect(d.opts.selection.contains("piano"));
    try t.clickText("总线 B");
    t.key(.up);
    t.key(.escape);
    try T.expectEqual(0, d.index);
    try t.clickText("总线 B");
    t.key(.up);
    t.key(.enter);
    try expectValue(d, "/channels/@piano/route", .{ .string = "总线 A" });
    try T.expectEqual(1, d.index);
}

test "scroll a nested 300-row declaration without mounting the hidden canvas or fields" {
    const Probe = struct {
        calls: usize = 0,
        fn draw(ptr: *anyopaque, _: *ui.Context, _: S, _: f32, _: f32, _: ?inspector.Canvas.Target, _: S) !void {
            const self: *@This() = @ptrCast(@alignCast(ptr));
            self.calls += 1;
        }
    };
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try Board.init(a);
    defer board.deinit();
    const d = &board.docs[0];
    var probe = Probe{};
    d.opts.canvas = .{ .ptr = &probe, .draw = Probe.draw, .explain = explainNothing };
    var fields: V = .{ .object = .empty };
    var children = std.json.Array.init(a);
    for (0..300) |i| {
        const spec = try parse(a, try a.print("{{\"type\":\"integer\",\"title\":\"元素 {d}\"}}", .{i}));
        try fields.object.put(a, try a.print("item{d}", .{i}), spec);
        try children.append(try parse(a, try a.print("{{\"kind\":\"field\",\"path\":\"/item{d}\"}}", .{i})));
    }
    try children.append(try parse(a,
        \\{"kind":"canvas","height":64,"editor":"local/view"}
    ));
    var group = try parse(a,
        \\{"kind":"group","title":"展开测试"}
    );
    try group.object.put(a, "children", .{ .array = children });
    d.opts.layout = group;
    d.opts.selection = .{};
    d.opts.schema = .{ .object = .empty };
    try d.opts.schema.object.put(a, "type", .{ .string = "object" });
    try d.opts.schema.object.put(a, "fields", fields);
    try schema.check(d.opts.schema);
    d.opts.logic = try schema.normalize(a, d.opts.schema, null);
    d.history.items[0] = d.opts.logic;
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    t.resize(300, 470);
    t.settle(0.2);
    try T.expectEqual(0, probe.calls);
    try T.expect(t.hasText("元素 0") and !t.hasText("元素 299"));
    try T.expect(t.ctx.last_focusable_ids.items.len < 24);
    t.scroll(100, 225, -15000);
    t.settle(0.2);
    try T.expect(!t.hasText("元素 0") and t.hasText("元素 299"));
    try T.expect(probe.calls > 0);
    try clickControl(&t, "元素 299", 0);
    t.typeText("89");
    t.key(.enter);
    try expectValue(d, "/item299", .{ .integer = 89 });
    const calls = probe.calls;
    t.scroll(100, 225, 15000);
    t.settle(0.2);
    try T.expectEqual(calls, probe.calls);
    try T.expect(t.hasText("元素 0") and !t.hasText("元素 299"));
}

test "a rejected action restores arguments, and retry keeps the opening revision" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try Board.init(a);
    defer board.deinit();
    try board.layouts(a);
    const mix = &board.docs[1];
    mix.opts.layout = null;
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    t.resize(1140, 730);
    t.settle(0.2);
    try t.clickText("复制通道");
    try t.clickText("请选择");
    try t.clickText("房间混响");
    try t.clickText("-1.50");
    t.typeText("-3.75");
    t.key(.enter);
    mix.reject_action = true;
    try t.clickText("执行");
    if (board.failure) |err| return err;
    try T.expect(t.hasText("提交未通过，输入已保留"));
    try T.expect(t.hasText("房间混响") and t.hasText("-3.75"));
    try T.expect(mix.last_action == null);
    mix.reject_action = false;
    mix.opts.revision = 12;
    try t.clickText("执行");
    try T.expectEqual(0, mix.last_action.?.revision);
    try T.expectEqualStrings("room", get(mix.last_action.?.args, "source").string);
    try T.expectEqual(-3.75, get(mix.last_action.?.args, "gain").float);
}

test "missing explicitly addressed object leaves other controls usable" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    const d = &board.docs[0];
    d.opts.layout = try parse(arena.allocator(),
        \\{"kind":"column","children":[{"kind":"field","path":"/notes/@missing/transpose"},{"kind":"field","path":"/notes/@n2/tune"}]}
    );
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    try T.expect(t.hasText("当前对象不存在"));
    try clickControl(&t, "微调", 0);
    t.typeText("9");
    t.key(.enter);
    try expectValue(d, "/notes/@n2/tune", .{ .integer = 9 });
    try expectValue(d, "/notes/@n1/tune", .{ .integer = 8 });
}

test "a sole initial row is selected once and nested lists retain concrete ancestors" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try Board.init(a);
    defer board.deinit();
    const doc = &board.docs[0];
    doc.panel.deinit();
    doc.* = try Document.init(a, try parse(a,
        \\{"id":"nested","icon":"music.note","path":"","keys":[],
        \\ "schema":{"type":"object","title":"对象","fields":{
        \\ "tracks":{"type":"array","title":"轨道","identity":true,"items":{"type":"object","fields":{
        \\   "clips":{"type":"array","title":"片段","identity":true,"label":"title","items":{"type":"object","fields":{
        \\     "title":{"type":"string"},"gain":{"type":"integer","title":"音量"},"mute":{"type":"boolean","title":"静音"}
        \\   }}}
        \\ }}}
        \\ }},
        \\ "logic":{"tracks":[{"$id":"hidden_id","clips":[{"$id":"same","title":"钢琴前奏","gain":123}]}]}}
    ));
    doc.opts.layout = try parse(a,
        \\{"kind":"column","children":[{"kind":"list","path":"/tracks"},{"kind":"list","path":"/tracks/@/clips"},
        \\ {"kind":"field","path":"/tracks/@/clips/@/gain"},{"kind":"field","path":"/tracks/@/clips/@/mute"}]}
    );
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    try T.expectEqual(0, doc.index);
    try T.expectEqualStrings("hidden_id", doc.opts.selection.keys[0]);
    try T.expect(!t.hasText("hidden_id"));
    try T.expect(t.hasText("钢琴前奏") and t.hasText("在「片段」里选一项"));
    try t.clickText("钢琴前奏");
    try T.expectEqualStrings("/tracks/@hidden_id/clips", doc.opts.selection.path);
    try T.expect(t.hasText("钢琴前奏") and !t.containsText("里选一项"));
    try clickControl(&t, "音量", 0);
    t.typeText("456");
    t.key(.enter);
    try expectValue(doc, "/tracks/@hidden_id/clips/@same/gain", .{ .integer = 456 });
    try T.expectEqual(1, doc.index);
    doc.opts.selection = .{};
    t.settle(0.2);
    try T.expectEqual(0, doc.opts.selection.keys.len);
    var pending: usize = 0;
    for (t.ctx.nodes.items) |node| {
        if (node.content == .text and std.mem.eql(u8, node.content.text.str, "在「轨道」里选一项")) pending += 1;
    }
    try T.expectEqual(1, pending);
    if (board.failure) |err| return err;
}

test "semantic multi-edit includes every row regardless of selection order" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    var board = try Board.init(arena.allocator());
    defer board.deinit();
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();

    const notes = &board.docs[0];
    const both = "/notes/@n1/transpose,/notes/@n3/transpose";
    try T.expectError(error.TargetNotFound, t.activateId("field/notes/@n1/transpose"));
    try t.runScript("id:field" ++ both ++ ";type:7;key:enter");
    try expectValue(notes, "/notes/@n1/transpose", .{ .integer = 7 });
    try expectValue(notes, "/notes/@n3/transpose", .{ .integer = 7 });

    notes.opts.selection.keys = &.{ "n3", "n1" };
    t.settle(0.2);
    try t.runScript("id:reset" ++ both);
    try expectValue(notes, "/notes/@n1/transpose", .{ .integer = 0 });
    try expectValue(notes, "/notes/@n3/transpose", .{ .integer = 0 });
    notes.opts.selection.keys = &.{ "n1", "n2" };
    t.settle(0.2);
    try T.expectError(error.TargetNotFound, t.activateId("field" ++ both));
    try T.expectEqual(2, notes.index);
    if (board.failure) |err| return err;
}

test "semantic option encoding, argument and view namespaces" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try Board.init(a);
    defer board.deinit();
    try board.layouts(a);
    const mix = &board.docs[1];
    const notes = &board.docs[0];
    notes.opts.local_source = .{ .schema = notes.opts.schema, .values = notes.opts.logic };
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();

    try t.runScript("id:field/channels/@lead/route;id:option/channels/@lead/route/%E6%80%BB%E7%BA%BF%20B");
    try expectValue(mix, "/channels/@lead/route", .{ .string = "总线 B" });
    try T.expectError(error.TargetNotFound, t.activateId("row/notes/@n2"));
    try t.runScript("id:view/row/notes/@n2;id:view/field/notes/@n2/transpose;type:4;key:enter");
    try expectValue(notes, "/notes/@n2/transpose", .{ .integer = 4 });

    mix.opts.layout = null;
    t.resize(1140, 730);
    t.settle(0.2);
    try t.runScript("id:action/copy;id:cancel/copy;id:action/copy;id:argument/copy/field/source;id:argument/copy/option/source/double");
    try t.runScript("id:argument/copy/field/gain;type:-9;key:enter;id:submit/copy");
    try T.expectEqualStrings("copy", mix.last_action.?.name);
    try T.expectEqualStrings("double", get(mix.last_action.?.args, "source").string);
    try T.expectEqual(-9, get(mix.last_action.?.args, "gain").integer);
    try T.expectEqual(1, mix.index);
    if (board.failure) |err| return err;
}

const styled =
    \\{"id":"styled","icon":"paintpalette","path":"","keys":[],
    \\ "schema":{"type":"object","title":"图形","fields":{
    \\  "parts":{"type":"array","title":"部件 · 从下往上","identity":true,"summary":["x","kind"],"items":{"type":"object","fields":{
    \\   "kind":{"type":"string","title":"图形","enum":["rect","path"],"labels":{"rect":"矩形","path":"路径"}},
    \\   "x":{"type":"number","title":"位置","unit":"px"},
    \\   "fill":{"type":"string","title":"填色","default":"#808080","display":{"style":"color"}},
    \\   "note":{"type":"string","title":"说明","display":{"lines":3}},
    \\   "radius":{"type":"number","title":"圆角","min":0,"max":50},
    \\   "d":{"type":"string","title":"轮廓"}}}},
    \\  "source":{"type":"ref","title":"来源","format":"ct.image"},
    \\  "file":{"type":"asset","title":"素材"}}},
    \\ "logic":{"parts":[{"$id":"a","kind":"rect","x":4,"fill":"#FF0000","note":"","radius":3,"d":""},
    \\   {"$id":"b","kind":"path","x":9,"fill":"#00FF0080","note":"","radius":0,"d":"M"}],"source":7,"file":0}}
;
const styled_layout =
    \\{"kind":"column","children":[{"kind":"field","path":"/parts/@/note"},{"kind":"list","path":"/parts"},{"kind":"field","path":"/parts/@/kind","control":"menu"},
    \\ {"kind":"field","path":"/parts/@/fill"},
    \\ {"kind":"field","path":"/parts/@/radius","when":{"path":"/parts/@/kind","is":["rect"]}},
    \\ {"kind":"field","path":"/parts/@/d","when":{"path":"/parts/@/kind","is":["path"]}},
    \\ {"kind":"field","path":"/source"},{"kind":"field","path":"/file"}]}
;
fn links(_: *anyopaque, a: A, kind: S, _: V, _: i64, _: S, _: ?S) anyerror!V {
    return parse(a, if (std.mem.eql(u8, kind, "ref")) "{\"7\":\"底图\"}" else "{\"3\":\"海.png\"}");
}

fn styledBoard(a: A) !Board {
    var board = try Board.init(a);
    const doc = &board.docs[0];
    doc.panel.deinit();
    doc.* = try Document.init(a, try parse(a, styled));
    doc.opts.layout = try parse(a, styled_layout);
    doc.opts.connections = .{ .ptr = @ptrCast(@constCast(styled.ptr)), .entries = links };
    doc.opts.can_open = true;
    doc.opts.can_import = true;
    return board;
}

test "choice titles, relevant controls, color strokes and a click away commit ordinary values" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try styledBoard(a);
    defer board.deinit();
    const doc = &board.docs[0];
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    // The first of several rows is ready to edit without a revision.
    try T.expectEqualStrings("a", doc.opts.selection.keys[0]);
    try T.expectEqual(0, doc.index);
    try T.expect(t.hasText("位置 4.00 px   图形 矩形") and t.hasText("圆角") and !t.hasText("轮廓"));
    // People choose a title. The work stores the declared value.
    try t.clickText("矩形");
    try t.clickText("路径");
    try expectValue(doc, "/parts/@a/kind", .{ .string = "path" });
    try T.expect(!t.hasText("圆角") and t.hasText("轮廓"));
    try expectValue(doc, "/parts/@a/radius", .{ .integer = 3 });
    // One drag over the color plane previews often and commits once.
    const index = doc.index;
    doc.preview_count = 0;
    try clickControl(&t, "填色色板", 0);
    var plane: ui.Rect = undefined;
    for (t.ctx.nodes.items) |node| if (node.content == .texture and node.rect.h > 100) {
        plane = node.rect;
    };
    t.drag(plane.x + 100, plane.y + 64, plane.x + plane.w - 1, plane.y + plane.h + 40);
    try T.expect(doc.preview_count > 0);
    try T.expectEqual(index + 1, doc.index);
    try expectValue(doc, "/parts/@a/fill", .{ .string = "#000000" });
    // The hue is still red after passing through black.
    t.click(plane.x + plane.w - 1, plane.y + 1);
    const red = (try merge.at(a, doc.opts.logic, "/parts/@a/fill")).string;
    try T.expect(red[1] == 'F' and red[3] == '0');
    t.key(.escape);
    // Clicking elsewhere keeps a finished entry.
    try clickControl(&t, "说明", 0);
    t.typeText("第一行");
    try clickControl(&t, "部件 2", 0);
    try expectValue(doc, "/parts/@a/note", .{ .string = "第一行" });
    if (board.failure) |err| return err;
}

test "a source opens, a file imports by choice or by drop and links have no reset" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try styledBoard(a);
    defer board.deinit();
    const doc = &board.docs[0];
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    try T.expect(t.hasText("#7 · 底图") and t.hasText("选择或导入文件"));
    for (t.ctx.a11y_items.items) |item| try T.expect(!std.mem.eql(u8, item.label, "复位来源"));
    try t.runScript("id:source/source");
    try T.expectEqual(7, doc.opened);
    try t.clickText("选择或导入文件");
    try t.runScript("id:import/file");
    try T.expectEqualStrings("chooser", doc.imported);
    const field = try at(&t, "选择或导入文件");
    t.drop(field.x, field.y, &.{"file:///tmp/%E6%B5%B7%20a.png"}, "");
    t.settle(0.2);
    try T.expectEqualStrings("/tmp/海 a.png", doc.imported);
    try T.expectEqual(0, doc.index);
    if (board.failure) |err| return err;
}

test "a picture that cannot be drawn says why and leaves the controls usable" {
    var arena: std.heap.ArenaAllocator = .init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var board = try styledBoard(a);
    defer board.deinit();
    const doc = &board.docs[0];
    doc.opts.layout = try parse(a,
        \\{"kind":"column","children":[{"kind":"canvas","editor":"p.a/main","height":90},{"kind":"canvas","editor":"p.a/large","height":90},
        \\ {"kind":"list","path":"/parts"},{"kind":"field","path":"/parts/@/x"}]}
    );
    const Broken = struct {
        var asked: usize = 0;
        fn draw(_: *anyopaque, _: *ui.Context, editor: S, _: f32, _: f32, _: ?inspector.Canvas.Target, _: S) !void {
            asked += 1;
            try T.expectEqualStrings("p.a/main", editor);
            return error.NoSource;
        }
        fn explain(_: *anyopaque, _: *ui.Context, _: anyerror) S {
            return "请先选择来源";
        }
    };
    doc.opts.canvas = .{ .ptr = @ptrCast(@constCast(styled.ptr)), .draw = Broken.draw, .explain = Broken.explain };
    // The one already shown on the stage is not drawn a second time.
    doc.opts.staged = "p.a/large";
    var t: ui.Tester = undefined;
    try setup(&board, &t);
    defer t.deinit();
    try T.expect(Broken.asked > 0 and t.hasText("请先选择来源"));
    try clickControl(&t, "位置", 0);
    t.typeText("12");
    t.key(.enter);
    try expectValue(doc, "/parts/@a/x", .{ .integer = 12 });
    if (board.failure) |err| return err;
}
