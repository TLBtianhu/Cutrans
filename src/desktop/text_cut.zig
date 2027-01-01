//! A CUT editor owns only unsaved text. Reads and writes go through Session
//! so validation, concurrent edits and the undo history match the inspector.
const std = @import("std");
const host = @import("session");
const j = host.j;
const ui = @import("nanoui").ui;
const ctl = @import("controls.zig");
const theme = @import("inspector").theme;
const observation = @import("observation.zig");
const heap = std.heap.c_allocator;

const Draft = struct {
    space: j.S,
    id: i64,
    input: ui.TextBuffer = .{},
    original: j.S = "",
    revision: ?i64 = null,
    dirty: bool = false,
    conflict: bool = false,
    focused: bool = false,
    submission: observation.Lane = .{},
    submitted: j.S = "",
    message: @import("diagnostic.zig").Notice = .{},

    fn deinit(self: *Draft) void {
        self.submission.cancel();
        heap.free(self.submitted);
        heap.free(self.space);
        heap.free(self.original);
        self.input.deinit();
        self.message.deinit();
    }

    fn problem(self: *Draft, comptime fmt: j.S, args: anytype) void {
        self.message.print(fmt, args);
    }

    fn failed(self: *Draft, err: anyerror, detail: ?j.S) void {
        self.conflict = err == error.Conflict or err == error.StaleRevision or err == error.StaleInput;
        const what: j.S = switch (err) {
            error.Conflict => "修改冲突，已保留原稿",
            error.StaleRevision => "原修订已失效，请复制修改后重载",
            else => @import("errors.zig").describe(err),
        };
        self.problem("{s} {s}", .{ what, detail orelse "" });
    }

    fn read(self: *Draft, a: j.A, session: anytype) !?j.V {
        const data = try j.obj(a, .{ .space = j.string(self.space), .id = j.int(self.id) });
        var detail: ?j.S = null;
        return session.call(a, "read", data, &detail) catch |err| {
            self.failed(err, detail);
            return null;
        };
    }

    fn submit(self: *Draft, a: j.A, session: anytype) !void {
        const revision = self.revision orelse return;
        if (!self.dirty or self.submission.task != null) return;
        const args = try j.obj(a, .{
            .space = j.string(self.space),
            .id = j.int(self.id),
            .revision = j.int(revision),
            .values = self.values(a) orelse return,
        });
        const copy = try heap.dupe(u8, self.input.text());
        errdefer heap.free(copy);
        if (@TypeOf(session) == *host.Session)
            try self.submission.submit(session, "write", args, false)
        else
            try session.queue(&self.submission, args);
        self.submitted = copy;
        self.message.clear();
    }

    fn complete(self: *Draft, c: *ui.Context, session: anytype) !void {
        const done = self.submission.poll(c) orelse return;
        defer done.release();
        defer {
            heap.free(self.submitted);
            self.submitted = "";
        }
        c.changed = true;
        _ = done.result catch |err| {
            self.dirty = !j.eq(self.input.text(), self.original);
            self.failed(err, done.detail);
            return;
        };
        if (j.eq(self.input.text(), self.submitted)) {
            // Read back the merged state next time this target is visible.
            self.conflict = false;
            self.revision = null;
            self.dirty = false;
            return;
        }
        // The author kept typing during validation. Preserve their exact
        // text and caret. Never claim that it includes another user's edits
        // or generated row keys that did not appear in the submitted text.
        self.dirty = true;
        const a = c.alloc();
        const current = try self.read(a, session) orelse return;
        const sent = try std.json.Stringify.valueAlloc(a, try j.field(done.args, "values"), .{});
        const saved = try std.json.Stringify.valueAlloc(a, try j.field(current, "value"), .{});
        if (j.eq(sent, saved)) {
            self.revision = try j.number(try j.field(current, "revision"));
            std.mem.swap(j.S, &self.original, &self.submitted);
        } else {
            self.problem("上次提交已合并其他内容，保留新输入和原修订供核对", .{});
        }
    }

    fn values(self: *Draft, a: j.A) ?j.V {
        var scanner = std.json.Scanner.initCompleteInput(a, self.input.text());
        defer scanner.deinit();
        var diagnostics: std.json.Diagnostics = .{};
        scanner.enableDiagnostics(&diagnostics);
        const value = std.json.parseFromTokenSourceLeaky(j.V, a, &scanner, .{
            .duplicate_field_behavior = .@"error",
        }) catch |err| {
            self.problem("JSON 第 {d} 行，第 {d} 字节 · {s}", .{
                diagnostics.getLine(), diagnostics.getColumn(), @import("errors.zig").describe(err),
            });
            return null;
        };
        if (value != .object) {
            self.problem("合成参数的根必须是 JSON 对象", .{});
            return null;
        }
        return value;
    }
};

pub const TextCut = struct {
    // Keep a separate draft for every edited target. Clean inactive documents
    // cost no memory and will be read afresh on the next visit.
    drafts: std.ArrayList(Draft) = .empty,
    active: ?usize = null,
    generation: usize = 0,

    pub const Summary = struct {
        drafts: usize = 0,
        conflicts: usize = 0,
        pending: usize = 0,
    };

    pub fn summary(self: *const TextCut, space: j.S) Summary {
        var result = Summary{};
        for (self.drafts.items) |draft| {
            if (!j.eq(draft.space, space)) continue;
            const submitting = draft.submission.task != null;
            if (submitting) result.pending += 1;
            if (!draft.dirty or (submitting and j.eq(draft.input.text(), draft.submitted))) continue;
            result.drafts += 1;
            if (draft.conflict) result.conflicts += 1;
        }
        return result;
    }

    pub fn badge(self: *const TextCut, space: j.S, id: i64) j.S {
        for (self.drafts.items) |draft| {
            if (id != draft.id or !j.eq(draft.space, space)) continue;
            if (draft.submission.task != null) return " · 提交中";
            if (draft.dirty) return if (draft.conflict) " · 冲突" else " · 草稿";
        }
        return "";
    }

    pub fn deinit(self: *TextCut) void {
        for (self.drafts.items) |*draft| draft.deinit();
        self.drafts.deinit(heap);
        self.* = .{};
    }

    fn select(self: *TextCut, c: *ui.Context, space: j.S, id: i64) !*Draft {
        if (self.active) |index| {
            const previous = &self.drafts.items[index];
            if (previous.id == id and j.eq(previous.space, space)) return previous;
            previous.input.retireField(c);
            previous.focused = false;
            previous.message.expanded = false;
            if (!previous.dirty and previous.submission.task == null) {
                previous.deinit();
                _ = self.drafts.swapRemove(index);
            }
            self.active = null;
        }
        self.generation +%= 1;
        for (self.drafts.items, 0..) |*existing, index| {
            if (existing.id == id and j.eq(existing.space, space)) {
                self.active = index;
                return existing;
            }
        }
        const owned_space = try heap.dupe(u8, space);
        errdefer heap.free(owned_space);
        try self.drafts.append(heap, .{ .space = owned_space, .id = id });
        self.active = self.drafts.items.len - 1;
        return &self.drafts.items[self.active.?];
    }

    fn load(self: *TextCut, c: *ui.Context, draft: *Draft, reply: j.V) !void {
        const revision = try j.number(try j.field(reply, "revision"));
        const source = try std.json.Stringify.valueAlloc(heap, try j.field(reply, "value"), .{ .whitespace = .indent_2 });
        errdefer heap.free(source);
        if (draft.input.replace(0, draft.input.text().len, source) != source.len) return error.OutOfMemory;
        heap.free(draft.original);
        draft.original = source;
        draft.revision = revision;
        draft.dirty = false;
        draft.conflict = false;
        draft.message.clear();
        // A reload starts a fresh local text undo stack, independent of CUT undo.
        draft.input.retireField(c);
        draft.input.want_caret = 0;
        draft.input.want_selection = null;
        self.generation +%= 1;
    }

    // A write is attached to its draft, not the tab currently on screen.
    // Drain receipts even after switching to another plugin or workspace.
    pub fn poll(self: *TextCut, c: *ui.Context, session: *host.Session) void {
        var index = self.drafts.items.len;
        while (index != 0) {
            index -= 1;
            const draft = &self.drafts.items[index];
            if (draft.submission.task == null) continue;
            draft.complete(c, session) catch |err| draft.failed(err, null);
            if (self.active != index and !draft.dirty and draft.submission.task == null) {
                draft.deinit();
                _ = self.drafts.swapRemove(index);
                if (self.active == self.drafts.items.len) self.active = index;
            }
        }
    }

    pub fn show(self: *TextCut, c: *ui.Context, session: *host.Session, space: j.S, id: i64) !void {
        try self.draw(c, session, space, id);
    }

    fn draw(self: *TextCut, c: *ui.Context, session: anytype, space: j.S, id: i64) !void {
        const ink = theme.palette(c);
        const a = c.alloc();
        const draft = try self.select(c, space, id);
        const current = try draft.read(a, session);
        const latest = if (current) |reply| try j.number(try j.field(reply, "revision")) else null;
        // read may borrow the current revision. Keep it alive for a possible
        // reload while parsing and laying out the text outside the coordinator.
        const pin = if (@TypeOf(session) == *host.Session and session.gate != null and current != null)
            session.pin(space) orelse return error.MissingSpace
        else
            null;
        if (@TypeOf(session) == *host.Session and pin != null) session.gate.?.unlock(session.io);
        defer if (@TypeOf(session) == *host.Session and pin != null) {
            session.gate.?.lockUncancelable(session.io);
            pin.?.release();
        };
        const pending = draft.submission.task != null;
        if (current) |reply| {
            if (!pending and (draft.revision == null or (!draft.dirty and !draft.focused and draft.revision != latest)))
                try self.load(c, draft, reply);
        }

        // A release after the active composition changes must not activate
        // the next composition's submit or discard button.
        ui.key(c, c.print("cut-text/{s}/{d}", .{ space, id }));
        const pane = theme.surface(ui.div(c).sizeFull().clip(), .panel, 9, null);
        defer pane.end();
        _ = pane.content.px(10);
        const header = ui.div(c).row().wFull().h(46).itemsCenter().gap(6).clip();
        ui.icon(c, "doc.text", .{ .size = 15, .color = if (draft.dirty) ink.selected else ink.accent });
        const caption = ui.div(c).grow().clip();
        ui.textf(c, theme.tint(ink.body, if (draft.dirty) ink.selected else ink.text), "CUT · #{d}{s}", .{
            id,
            if (pending) "  正在提交…" else if (draft.dirty) "  已修改" else "",
        });
        caption.end();
        const reload = button(c, if (draft.dirty) "放弃并重载" else "重新读取", !pending and current != null, false);
        const submit_now = button(c, "提交修改", !pending and draft.dirty and current != null and draft.revision != null, true);
        header.end();
        // Update the buffer before textArea lends its slices to this frame.
        if (reload) try self.load(c, draft, current.?);
        if (submit_now) {
            try draft.submit(a, session);
            c.animationFrame();
        }
        if (reload or submit_now) c.changed = true;

        const box = theme.surface(ui.div(c).wFull().grow().clip(), .well, 6, null);
        _ = box.content.p(9).clip();
        if (draft.revision != null or draft.dirty) {
            const rect = c.rects.get(c.node(box.content.index).id);
            if (rect == null) c.frameIn(0);
            const height = if (rect) |r| r.h - 18 else 120;
            const line = c.text.font(.{ .size = 13 }).lineHeight();
            const count: u8 = @intFromFloat(std.math.clamp(@floor(height / line), 1, 255));
            ui.keyInt(c, self.generation);
            const start = c.a11y_items.items.len;
            const edit = ui.textArea(c, &draft.input, .{
                .placeholder = "合成参数 JSON",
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
                if (item.role == .text_field) item.target = ctl.target("cut", "text");
            }
            draft.focused = edit.focused;
            if (edit.changed) {
                draft.dirty = !j.eq(draft.input.text(), draft.original);
                if (!draft.dirty) draft.conflict = false;
                draft.message.clear();
                c.changed = true;
            }
        }
        const failed = draft.message.text().len != 0;
        if (draft.focused or failed) box.focus(failed);
        box.end();

        const foot = ui.div(c).row().wFull().h(36).itemsCenter().gap(8).clip();
        defer foot.end();
        if (failed) {
            ui.icon(c, "exclamationmark.triangle", .{ .size = 13, .color = ink.error_text });
            draft.message.show(c, "cut", draft.message.text(), null);
        } else if (draft.submission.task != null) {
            ctl.led(c, ink.accent);
            ui.text(c, "正在校验，后续输入保留在草稿中", ink.detail);
        } else if (draft.revision) |revision| {
            ctl.led(c, if (draft.dirty or latest != revision) ink.selected else ink.accent);
            ui.textf(c, ink.detail, "基于修订 {d}", .{revision});
            if (latest != null and latest.? > revision)
                ui.textf(c, theme.tint(ink.detail, ink.selected), "当前 {d} · 提交时合并", .{latest.?})
            else if (!draft.dirty)
                ui.text(c, "与当前合成一致", theme.tint(ink.detail, ink.accent));
        }
    }
};

fn button(c: *ui.Context, label: j.S, enabled: bool, primary: bool) bool {
    return ctl.button(c, label, .{
        .enabled = enabled,
        .primary = primary,
        .icon = if (primary) "checkmark" else "arrow.clockwise",
        .target = if (primary) ctl.target("cut", "commit") else ctl.target("cut", "reload"),
    });
}

test "CUT input survives a target switch and conflict, reload discards only the active draft" {
    std.testing.refAllDecls(TextCut);
    const t = std.testing;
    const Harness = struct {
        cut: TextCut = .{},
        id: i64 = 1,
        space: j.S = "s1",
        revision: i64 = 10,
        writes: usize = 0,
        observed: i64 = 0,
        saved: i64 = 2,
        conflict: bool = true,
        hold: bool = false,
        failure: ?anyerror = null,

        fn call(self: *@This(), a: j.A, op: j.S, args: j.V, detail: *?j.S) anyerror!j.V {
            if (!j.eq(self.space, try j.str(args, "space")) or (!j.eq(op, "read") and self.id != (try j.field(args, "id")).integer))
                return error.WrongTarget;
            if (j.eq(op, "read")) {
                const values = try j.obj(a, .{ .n = j.int(self.saved), .other = j.int(self.revision) });
                return j.obj(a, .{ .value = values, .revision = j.int(self.revision) });
            }
            if (!j.eq(op, "write")) return error.WrongCommand;
            self.writes += 1;
            self.observed = (try j.field(args, "revision")).integer;
            if (self.conflict) {
                const lines: [110]j.S = @splat("冲突发生在相同字段，之前的输入仍在。");
                detail.* = try a.print("/n\n{s}\n冲突记录末行", .{try std.mem.join(a, "\n", &lines)});
                return error.Conflict;
            }
            self.saved = try j.number(try j.field(try j.field(args, "values"), "n"));
            self.revision += 1;
            return j.obj(a, .{ .revision = j.int(self.revision) });
        }

        fn view(self: *@This(), c: *ui.Context) void {
            for (self.cut.drafts.items) |*draft| {
                draft.complete(c, self) catch |err| {
                    self.failure = err;
                };
            }
            self.cut.draw(c, self, self.space, self.id) catch |err| {
                self.failure = err;
            };
        }

        fn queue(self: *@This(), lane: *observation.Lane, args: j.V) !void {
            const task = try heap.create(observation.Request);
            task.* = .{ .op = "write" };
            errdefer task.release();
            const a = task.arena.allocator();
            task.args = try j.clone(a, args);
            task.result = self.call(a, "write", task.args, &task.detail);
            task.ready.store(!self.hold, .release);
            lane.task = task;
        }

        fn counts(c: *ui.Context) [4]usize {
            var snapshots: usize = 0;
            var edits = c.edits.valueIterator();
            while (edits.next()) |edit| snapshots += edit.undo.count;
            return .{ c.edits.count(), snapshots, c.scroll.count(), c.scroll_max.count() };
        }

        fn typeIn(tester: *ui.Tester, source: j.S) void {
            tester.click(100, 88);
            tester.textOps(&.{ .{ .command = .select_all }, .{ .insert = source } });
            tester.frame();
        }
    };

    var h = Harness{};
    defer h.cut.deinit();
    var tester: ui.Tester = undefined;
    try tester.init(t.allocator, .init(&h, Harness.view), .{ .width = 460, .height = 320 });
    defer tester.deinit();
    tester.settle(3);
    // Exercise both reload paths and a clean target switch. Each generation
    // starts fresh, but undo and redo must still work while it is active.
    const cycles = 12;
    const before = Harness.counts(&tester.ctx);
    const long_text: [30]u8 = @splat('\n');
    for (0..cycles) |_| {
        Harness.typeIn(&tester, &long_text);
        const draft = &h.cut.drafts.items[h.cut.active.?];
        try t.expect(tester.ctx.scroll.contains(draft.input.last_id));
        try t.expect(tester.shortcut(.{ .key = 'z', .cmd = true }));
        try t.expectEqualStrings(draft.original, draft.input.text());
        try t.expect(tester.shortcut(.{ .key = 'z', .cmd = true, .shift = true }));
        try t.expectEqualStrings(&long_text, draft.input.text());
        try tester.clickText("放弃并重载");
        tester.click(100, 88);
        try t.expect(tester.shortcut(.{ .key = 'z', .cmd = true }));
        try t.expectEqualStrings(draft.original, draft.input.text());
        try tester.clickText("重新读取");
        tester.click(100, 88);
        h.id = if (h.id == 1) 2 else 1;
        tester.settle(2);
    }
    const after = Harness.counts(&tester.ctx);
    std.debug.print("CUT {d} reload/discard/switch cycles [edits, snapshots, scroll, scroll_max]: {any} -> {any}\n", .{ cycles, before, after });
    try t.expectEqualSlices(usize, &before, &after);
    try t.expect(tester.containsText("基于修订 10"));
    Harness.typeIn(&tester, "{\n bad");
    try tester.clickText("提交修改");
    try t.expect(tester.containsText("JSON 第 2 行"));
    try t.expectEqual(0, h.writes);
    Harness.typeIn(&tester, "{\"n\":4}");
    h.id = 2;
    tester.settle(2);
    try t.expect(!tester.containsText("已修改"));
    Harness.typeIn(&tester, "{\"n\":77}");
    const submit_rect = tester.findText("提交修改") orelse return error.MissingSubmit;
    tester.down(submit_rect.x + submit_rect.w / 2, submit_rect.y + submit_rect.h / 2);
    h.id = 1;
    h.revision = 11;
    tester.up();
    tester.settle(2);
    try t.expectEqual(0, h.writes);
    try t.expect(tester.containsText("基于修订 10"));
    try t.expect(tester.containsText("当前 11"));
    try tester.clickText("提交修改");
    try t.expect(tester.containsText("修改冲突"));
    try t.expectEqual(TextCut.Summary{ .drafts = 2, .conflicts = 1 }, h.cut.summary("s1"));
    try t.expectEqual(TextCut.Summary{}, h.cut.summary("s2"));
    try t.expectEqualStrings(" · 冲突", h.cut.badge("s1", 1));
    try t.expect(tester.containsText("/n"));
    try tester.clickText("详情");
    tester.settle(3);
    try t.expect(tester.containsText("修改冲突"));
    try t.expect(!tester.containsText("冲突记录末行"));
    try tester.clickText("末尾");
    tester.settle(2);
    try t.expect(tester.containsText("冲突记录末行"));
    try tester.clickText("首行");
    tester.settle(2);
    try t.expect(!tester.containsText("冲突记录末行"));
    try tester.clickText("关闭");
    tester.settle(2);
    try t.expectEqual(1, h.writes);
    try t.expectEqual(10, h.observed);
    try t.expectEqualStrings("{\"n\":4}", h.cut.drafts.items[h.cut.active.?].input.text());
    try tester.clickText("放弃并重载");
    tester.settle(2);
    try t.expect(tester.containsText("基于修订 11"));
    try t.expectEqual(TextCut.Summary{ .drafts = 1 }, h.cut.summary("s1"));
    try t.expect(!tester.containsText("已修改"));
    h.id = 2;
    h.space = "s2";
    tester.settle(2);
    try t.expect(!tester.containsText("已修改"));
    h.space = "s1";
    h.conflict = false;
    tester.settle(2);
    try tester.clickText("提交修改");
    tester.settle(2);
    try t.expectEqual(2, h.writes);
    try t.expectEqual(10, h.observed);
    try t.expectEqual(77, h.saved);
    try t.expect(tester.containsText("基于修订 12"));
    try t.expect(tester.containsText("\"other\": 12"));
    h.hold = true;
    Harness.typeIn(&tester, "{\"n\":80,\"other\":13}");
    try tester.clickText("提交修改");
    tester.settle(2);
    try t.expect(tester.containsText("正在校验"));
    Harness.typeIn(&tester, "{\"n\":81,\"other\":13}");
    const pending = h.cut.drafts.items[h.cut.active.?].submission.task.?;
    h.id = 1;
    tester.settle(2);
    Harness.typeIn(&tester, "{\"n\":13}");
    pending.ready.store(true, .release);
    tester.settle(2);
    try t.expectEqualStrings("{\"n\":13}", h.cut.drafts.items[h.cut.active.?].input.text());
    h.id = 2;
    tester.settle(2);
    try t.expectEqualStrings("{\"n\":81,\"other\":13}", h.cut.drafts.items[h.cut.active.?].input.text());
    try t.expect(tester.containsText("基于修订 13"));
    try t.expectEqual(3, h.writes);
    try t.expect(h.failure == null);
}
