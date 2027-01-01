//! Two complete NanoUI views over one real Session. Use the same packages
//! and isolated runtime as the single-window desktop script.
const std = @import("std");
const ui = @import("nanoui").ui;
const host = @import("session");
const j = host.j;
const Editor = @import("inspector_editor").Editor;
const expect = std.testing.expect;

const Window = struct {
    editor: Editor,
    tester: ui.Tester,

    fn open(self: *Window, session: *host.Session, space: j.S, width: f32) !void {
        self.editor = try Editor.init(session, space, 1);
        errdefer self.editor.deinit();
        var view = ui.View.init(&self.editor, Editor.view);
        view.after_frame = Editor.afterFrame;
        try self.tester.init(std.heap.page_allocator, view, .{
            .width = width,
            .height = 520,
            .scale = 2,
        });
        self.tester.settle(0.1);
    }

    fn close(self: *Window) void {
        self.tester.deinit();
        self.editor.deinit();
    }

    fn canvas(self: *Window) !ui.Rect {
        for (self.tester.ctx.a11y_items.items) |item| {
            if (j.eq(item.label, "demo.dial/main")) return self.tester.ctx.nodes.items[item.node_index].rect;
        }
        return error.MissingCanvas;
    }

    fn verify(self: *Window, preview: bool, value: j.S) !void {
        self.tester.frame();
        if (self.editor.failure) |err| return err;
        try expect(self.editor.preview == preview);
        for (self.editor.controls) |item| {
            if (j.eq(item.label, "位置")) return std.testing.expectEqualStrings(value, item.value);
        }
        for (self.editor.controls) |item| std.log.err("present control: {s} {s}", .{ item.label, item.value });
        return error.MissingSlider;
    }

    fn choose(self: *Window, script: j.S) !void {
        try self.tester.runScript(script);
        if (self.editor.failure) |err| return err;
    }

    fn checkGuide(self: *Window, visible: bool) !ui.Rect {
        self.tester.settle(0.1);
        if (self.editor.failure) |err| return err;
        const pixels = self.tester.ctx.textures.items[0];
        const red = pixels.bgra[4 * (pixels.width / 2) + 2];
        try expect(red == @as(u8, if (visible) 255 else 30));
        for (self.tester.ctx.a11y_items.items) |item| {
            if (!j.eq(item.label, "显示中线")) continue;
            try expect(item.selected == visible);
            return self.tester.ctx.nodes.items[item.node_index].rect;
        }
        return error.MissingViewSetting;
    }
};

fn observe(session: *host.Session, a: j.A, space: j.S, rev: i64, value: f64) !void {
    var detail: ?j.S = null;
    const args = try j.obj(a, .{ .space = j.string(space), .id = j.int(1) });
    const result = try session.call(a, "observe", args, &detail);
    try expect((try j.field(result, "revision")).integer == rev);
    try expect((try j.field(try j.field(result, "value"), "reading")).float == value);
}

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    const home = init.environ_map.get("CUTRANS_HOME") orelse return error.MissingHome;
    const runtime = init.environ_map.get("CUTRANS_RUNTIME") orelse return error.MissingRuntime;
    var s = try host.Session.init(init.io, a, home, runtime);
    defer s.deinit();
    var detail: ?j.S = null;
    errdefer if (detail) |reason| std.log.err("{s}", .{reason});
    for (args[1..]) |path| _ = try s.call(a, "install", try j.obj(a, .{ .path = j.string(path) }), &detail);
    const space = try j.str(try s.call(a, "blank", j.empty, &detail), "space");
    _ = try s.call(a, "create", try j.obj(a, .{ .space = j.string(space), .plugin = j.string("demo.dial") }), &detail);
    {
        var right: Window = undefined;
        try right.open(&s, space, 496);
        defer right.close();
        try right.verify(false, "0.25");
        {
            var left: Window = undefined;
            try left.open(&s, space, 456);
            defer left.close();
            try expect(!j.eq(left.editor.observer, right.editor.observer));
            try expect(s.gestures.contexts.items.len == 2);
            const box = try left.canvas();
            try expect(box.w < (try right.canvas()).w);
            left.tester.down(box.x + box.w / 2, box.y + 32);
            left.tester.move(box.x + box.w * 0.75, box.y + 32);
            try left.verify(true, "0.75");
            try right.verify(false, "0.25");
            try observe(&s, a, space, 1, 0.25);
            left.tester.up();
            try right.verify(false, "0.75");
            try observe(&s, a, space, 2, 0.75);
            for ([_]*Window{ &left, &right }) |window| {
                try window.choose("click:编辑器;id:menu/inspectors/desk.dial/strip");
                try window.tester.clickText("视图参数");
                _ = try window.checkGuide(true);
            }
            const toggle = try left.checkGuide(true);
            left.tester.click(toggle.x + toggle.w / 2, toggle.y + toggle.h / 2);
            _ = try left.checkGuide(false);
            _ = try right.checkGuide(true);
            try observe(&s, a, space, 2, 0.75);
            try left.choose("click:编辑器;click:插件布局");
            try right.choose("click:编辑器;click:插件布局");
            try right.tester.clickText("细调");
            try expect(!right.tester.hasText("位置"));
            left.tester.down(box.x + box.w / 2, box.y + 32);
            try left.verify(true, "0.50");
            // Close the first window with a pointer still down.
        }
        // The right window retains one local and one standalone view.
        try expect(s.gestures.contexts.items.len == 2);
        right.tester.frame();
        try expect(!right.tester.hasText("位置"));
        try right.tester.clickText("细调");
        try right.verify(false, "0.75");
        try observe(&s, a, space, 2, 0.75);
        try right.choose("click:编辑器;id:menu/inspectors/desk.dial/strip");
        try expect(right.editor.picker.standalone != null);
        _ = try s.call(a, "uninstall", try j.obj(a, .{ .plugin = j.string("desk.dial") }), &detail);
        try right.verify(false, "0.75");
        try expect(right.editor.picker.standalone == null);
        try observe(&s, a, space, 2, 0.75);
    }
    try expect(s.gestures.contexts.items.len == 0);
    const report = try std.json.Stringify.valueAlloc(a, .{
        .windows = 2,
        .drag = .{ .left = 0.75, .right = 0.25, .projection = 0.25 },
        .commit = .{ .revision = 2, .right = 0.75 },
        .centerGuide = .{ .revision = 2, .left = false, .right = true, .checkedPixels = true },
        .closeWithPointerDown = .{ .revision = 2, .right = 0.75, .stillCollapsed = true },
        .editorRemoval = .{ .revision = 2, .restoredLayout = true },
        .retainedObservers = s.gestures.contexts.items.len,
    }, .{});
    try std.Io.File.stdout().writeStreamingAll(init.io, report);
}
