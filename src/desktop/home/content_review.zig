//! Reuse the proposed steps verbatim. Only the selected observation and
//! its local request fields belong to this modal. Neither is a CUT edit.
const std = @import("std");
const host = @import("session");
const j = host.j;
const ui = @import("nanoui").ui;
const inspector = @import("inspector");
const theme = inspector.theme;
const ctl = @import("../controls.zig");
const observation = @import("../observation.zig");
const errors = @import("../errors.zig");
const Selection = @import("../inspector/inspector_settings.zig").Selection;
const alloc = std.heap.page_allocator;

pub const Review = struct {
    index: usize = 0,
    panel: inspector.Panel = .init(alloc),
    selection: Selection = .{},
    values: j.V = .null,
    generation: u64 = 0,
    storage: std.heap.ArenaAllocator = .init(alloc),
    lane: observation.Lane = .{},
    held: ?*observation.Request = null,

    pub fn reset(self: *Review) void {
        self.lane.cancel();
        if (self.held) |done| done.release();
        self.panel.deinit();
        self.selection.deinit();
        self.storage.deinit();
        self.* = .{};
    }

    fn submit(self: *Review, c: *ui.Context, session: *host.Session, plan: j.V, id: j.V, request: j.V) !void {
        const a = c.alloc();
        var args = try j.copy(a, plan);
        try args.object.put(a, "target", id);
        try args.object.put(a, "includeBefore", .{ .bool = true });
        try args.object.put(a, "request", request);
        self.lane.cancel();
        if (self.held) |done| done.release();
        self.held = null;
        var fresh = std.heap.ArenaAllocator.init(alloc);
        errdefer fresh.deinit();
        const next = try j.clone(fresh.allocator(), request);
        try self.lane.submitPrepared(session, "transaction", args, prepare);
        self.storage.deinit();
        self.storage = fresh;
        self.values = next;
        self.generation += 1;
        c.animationFrame();
    }

    pub fn show(self: *Review, c: *ui.Context, session: *host.Session, plan: j.V, nodes: []const j.V) !void {
        const ink = theme.palette(c);
        const a = c.alloc();
        const node = nodes[self.index];
        const id = try j.field(node, "id");
        const bar = ui.div(c).row().itemsCenter().wFull().gap(9);
        const prev = ctl.button(c, "上一份", .{ .enabled = self.index > 0, .target = ctl.target("usage", "prev") });
        const title = c.print("#{d}  {s}", .{ id.integer, try j.str(node, "title") });
        const name = ui.div(c).grow().clip().tooltip(title, .{});
        ui.access.describe(c, name.index, .{ .role = .static_text, .label = title, .target = ctl.target("usage", "target") });
        ui.text(c, title, ink.body);
        name.end();
        ui.textf(c, ink.detail, "{d} / {d}", .{ self.index + 1, nodes.len });
        const next = ctl.button(c, "下一份", .{ .enabled = self.index + 1 < nodes.len, .target = ctl.target("usage", "next") });
        bar.end();
        if (prev or next) {
            const index = if (prev) self.index - 1 else self.index + 1;
            self.reset();
            self.index = index;
            return;
        }
        const modules = session.modulesOf(try j.str(plan, "space"));
        const producer = modules.manifest(try j.str(node, "plugin")) orelse return error.MissingPackage;
        const format = modules.format(try j.str(producer, "projection")) orelse return error.MissingFormat;
        const schema = j.get(format, "request");
        if (self.values == .null) {
            const values = if (schema) |spec| try host.schema.normalize(a, spec, j.empty) else j.empty;
            try self.submit(c, session, plan, id, values);
        }
        ui.key(c, c.print("review/{d}", .{id.integer}));
        const body = ui.div(c).wFull().row().grow().gap(10).clip();
        defer body.end();
        if (schema) |spec| if ((try j.field(spec, "fields")).object.count() != 0) {
            // Use the format's own field types, units, defaults and ranges.
            // Do not add an implicit time field to a static projection.
            const params = ui.div(c).w(if (c.size.w >= 940) 280 else 224).hFull().clip();
            defer params.end();
            const start = c.a11y_items.items.len;
            const event = try self.panel.show(c, .{
                .id = "sample-request",
                .title = "取样条件",
                .schema = spec,
                .logic = try j.clone(a, self.values),
                .revision = self.generation,
                .selection = self.selection.value,
            });
            for (c.a11y_items.items[start..]) |*item| if (item.target) |*target| {
                target.id = c.print("usage/request/{s}", .{target.id});
                target.scope = "usage";
            };
            switch (event) {
                .select => |selection| try self.selection.set(selection),
                .commit => |change| {
                    const patched = try host.patchValues(a, self.values, change.patches);
                    const normalized = host.schema.normalize(a, spec, patched) catch |err| {
                        _ = self.panel.restoreInput();
                        ui.text(c, errors.message(a, err, ""), theme.tint(ink.detail, ink.error_text));
                        return;
                    };
                    try self.submit(c, session, plan, id, normalized);
                },
                else => {},
            }
        };
        const content = ui.div(c).grow().hFull().gap(8).clip();
        defer content.end();
        if (self.held == null) self.held = self.lane.poll(c);
        const done = self.held orelse return ui.text(c, "正在取样…", ink.detail);
        const result = done.result catch |err| {
            var style = theme.tint(ink.body, ink.error_text);
            style.wrap = true;
            ui.text(c, errors.message(a, err, done.detail orelse ""), style);
            ui.text(c, "可调整取样条件，或换一份能直接输出内容的下游合成。", ink.detail);
            return;
        };
        const sample = try j.field(result, "sample");
        const comparison = try j.field(sample, "comparison");
        const changed = (try j.field(comparison, "changed")).bool;
        const status = if (changed) "此处取样有变化" else "此处取样相同";
        const info = ui.div(c).wFull().clip();
        ui.access.describe(c, info.index, .{ .role = .static_text, .label = status, .target = ctl.target("usage", "difference") });
        ui.text(c, status, theme.tint(ink.section, ink.accent));
        info.end();
        const cards = ui.div(c).row().wFull().grow().gap(8);
        defer cards.end();
        const sides: *const [2]Side = @ptrCast(@alignCast(done.prepared orelse return error.Cancelled));
        sides[0].show(c, done.raw.original.?, "before", "当前", try j.str(comparison, "before"));
        sides[1].show(c, &done.raw, "after", "插入后", try j.str(comparison, "after"));
    }
};

fn prepare(task: *observation.Request) !*const anyopaque {
    const a = task.arena.allocator();
    const after = try j.field(try task.result, "sample");
    const before = try j.field(try j.field(after, "comparison"), "original");
    const sides = try a.create([2]Side);
    sides.* = .{ .{}, .{} };
    sides[0].caption = try sides[0].describe(task, before, task.raw.original orelse return error.MissingField);
    sides[1].caption = try sides[1].describe(task, after, &task.raw);
    return sides;
}

const Side = struct {
    caption: j.S = "",
    low: [100]f32 = @splat(0),
    high: [100]f32 = @splat(0),

    fn describe(self: *Side, task: *observation.Request, sample: j.V, raw: *const host.media.Raw) !j.S {
        const a = task.arena.allocator();
        if (task.cancelled.load(.acquire)) return error.Cancelled;
        if (j.get(sample, "value") orelse j.get(sample, "summary")) |value|
            return std.json.Stringify.valueAlloc(a, value, .{});
        if (raw.bytes) |bytes| return a.print("{d} B   {x}{s}", .{ bytes.len, bytes[0..@min(bytes.len, 12)], if (bytes.len > 12) "…" else "" });
        if (raw.audio) |sound| {
            const samples = std.mem.bytesAsSlice(u32, sound.pcm);
            var peak: f32 = 0;
            for (samples, 0..) |bits, i| {
                if (i % 4096 == 0 and task.cancelled.load(.acquire)) return error.Cancelled;
                const v: f32 = @bitCast(std.mem.littleToNative(u32, bits));
                const slot = i * self.low.len / samples.len;
                self.low[slot] = @min(self.low[slot], v);
                self.high[slot] = @max(self.high[slot], v);
                peak = @max(peak, @abs(v));
            }
            return a.print("{d} 声道 · {d} 帧 · {d} Hz\n峰值 {d:.4} · 延迟 {d} 帧", .{ sound.channels, sound.frames, sound.rate, peak, sound.latency });
        }
        if (raw.image) |img| return a.print("{d} × {d}", .{ img.width, img.height });
        return "无可显示的内容";
    }

    fn show(self: *const Side, c: *ui.Context, raw: *const host.media.Raw, comptime action: j.S, label: j.S, digest: j.S) void {
        const ink = theme.palette(c);
        const caption = self.caption;
        const box = ui.div(c).grow().hFull().clip().tooltip(digest, .{});
        ui.access.describe(c, box.index, .{ .role = .group, .label = label, .value = caption, .target = ctl.target("usage", action) });
        const face = theme.surface(box, .well, 8, null);
        defer face.end();
        _ = face.content.p(11).gap(8).clip();
        ui.text(c, label, ink.section);
        if (raw.image) |img| {
            const tile = ui.div(c).wFull().grow().clip().center();
            defer tile.end();
            c.node(tile.index).layout_dependent = true;
            if (c.rects.get(c.node(tile.index).id)) |r| {
                const w: f32 = @floatFromInt(img.width);
                const h: f32 = @floatFromInt(img.height);
                const scale = @min(r.w / w, r.h / h);
                if (scale > 0) ui.texture(c, .{ .width = .{ .px = w * scale }, .height = .{ .px = h * scale } }, observation.texture(img), .{ 0, 0, 1, 1 }, 1);
            } else c.changed = true;
        }
        if (raw.audio != null) {
            const wave = ui.canvas(c, .{ .width = .fill, .height = if (raw.image != null) .{ .px = 54 } else .fill });
            const step = wave.size.w / self.low.len;
            const mid = wave.size.h * 0.5;
            for (self.low, self.high, 0..) |lo, hi, i| {
                const x = (@as(f32, @floatFromInt(i)) + 0.5) * step;
                wave.line(.{ .x = x, .y = mid * (1 - @min(hi, 1)) - 0.5 }, .{ .x = x, .y = mid * (1 - @max(lo, -1)) + 0.5 }, .{ .width = @max(1, step * 0.82), .color = ink.accent });
            }
        }
        const text = ui.div(c).wFull();
        defer text.end();
        if (raw.image == null and raw.audio == null) _ = text.grow().scrollY();
        if (raw.audio != null) {
            var rows = std.mem.splitScalar(u8, caption, '\n');
            while (rows.next()) |row| ui.text(c, row, ink.detail);
        } else {
            var style = ink.body;
            style.wrap = true;
            ui.text(c, caption, style);
        }
    }
};
