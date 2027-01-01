//! One per studio. Only the selected preview survives a frame. No proposal,
//! plugin handle or mutable environment data is retained by this panel.
const std = @import("std");
const ui = @import("nanoui").ui;
const ctl = @import("controls.zig");
const theme = @import("inspector").theme;
const host = @import("session");
const j = host.j;
const eq = j.eq;
const S = j.S;
const V = j.V;
const Playback = host.playback.Playback;
const observe_ui = @import("observation.zig");
const Resources = @import("runtime_resources.zig").Panel;
const backing = std.heap.page_allocator;
const Arena = std.heap.ArenaAllocator;

fn button(c: *ui.Context, label: S, primary: bool) bool {
    return ctl.button(c, label, .{ .primary = primary });
}

fn jobButton(c: *ui.Context, key: S, label: S, action: S, icon: S) bool {
    return ctl.button(c, label, .{
        .primary = eq(action, "commit"),
        .icon = icon,
        .danger = eq(action, "discard"),
        .target = .{ .id = c.print("job/{s}/{s}", .{ key, action }), .scope = "tasks", .action = action },
    });
}

fn statusName(status: S) S {
    if (eq(status, "queued")) return "排队中";
    if (eq(status, "running")) return "计算中";
    if (eq(status, "prepared")) return "已准备";
    if (eq(status, "ready")) return "待采纳";
    if (eq(status, "committed")) return "已采纳";
    if (eq(status, "exported")) return "已导出";
    if (eq(status, "cancelled")) return "已取消";
    if (eq(status, "failed")) return "失败";
    return status;
}

fn isPreparation(job: V) bool {
    return eq(j.str(job, "kind") catch "", "prepare");
}

fn title(c: *ui.Context, session: *host.Session, space: S, job: V) !S {
    const id = try j.id(try j.field(job, "id"));
    const prepare = isPreparation(job);
    const name = if (prepare) (if (eq(try j.str(job, "phase"), "code")) "预热代码" else "预热取样") else try j.str(job, "name");
    const snapshot = (session.borrow(space) orelse return error.MissingSpace).value;
    const comp = j.comp(c.alloc(), snapshot, id) catch return c.print("#{d} · {s}", .{ id, name });
    if (prepare) return c.print("{s}  ·  #{d} {s}", .{ name, id, try j.str(comp, "title") });
    const manifest = session.modulesOf(space).manifest(try j.str(comp, "plugin")) orelse return name;
    const action = j.get(j.get(manifest, "actions") orelse .null, name) orelse return name;
    const prefix: S = if (j.get(job, "output") != null) "导出 " else if ((j.get(action, "output") orelse V{ .bool = false }).bool) "生成素材 · " else "";
    return c.print("{s}{s}  ·  #{d} {s}", .{ prefix, try j.str(action, "title"), id, try j.str(comp, "title") });
}

fn progressBar(c: *ui.Context, amount: f32, color: ui.Color) void {
    const ink = theme.palette(c);
    const groove = theme.surface(ui.div(c).wFull().h(6), .well, 3, null);
    defer groove.end();
    const width = if (c.rects.get(c.node(groove.content.index).id)) |r| r.w else 0;
    c.node(groove.content.index).layout_dependent = true;
    if (width > 0 and amount > 0) {
        const done = ui.div(c).w(width * std.math.clamp(amount, 0, 1)).hFull().rounded(2);
        _ = done.bg(color.mix(.white, 0.24)).gradient(color.mix(ink.dark, 0.1));
        done.end();
    }
}

const Preview = struct {
    revision: i64 = -1,
    time: f64 = 0,
    picture: ?host.media.Image = null,
    value: V = .null,
    channels: u16 = 0,
    peaks: [128]f32 = @splat(0),
    const width = 480;
    const height = 270;

    fn capture(p: *Preview, a: j.A, done: *observe_ui.Request, revision: i64, t: f64) !void {
        const sample = try done.result;
        const media = done.raw;
        if (media.image) |image| {
            if (image.width != width or image.height != height) return error.InvalidImageSize;
            p.picture = image.retain();
        }
        if (media.audio) |audio| {
            p.channels = audio.channels;
            const pcm = std.mem.bytesAsSlice(u32, audio.pcm);
            for (pcm, 0..) |bits, i| {
                const v: f32 = @bitCast(std.mem.littleToNative(u32, bits));
                const slot = i * p.peaks.len / pcm.len;
                p.peaks[slot] = @max(p.peaks[slot], @abs(v));
            }
        }
        if (media.bytes) |bytes| {
            p.value = try j.obj(a, .{ .bytes = j.int(@intCast(bytes.len)), .hex = j.string(try a.print("{x}", .{bytes[0..@min(32, bytes.len)]})) });
        } else if (j.get(sample, "value") orelse j.get(sample, "summary")) |value| p.value = try j.clone(a, value);
        p.revision = revision;
        p.time = t;
    }

    fn draw(p: *const Preview, c: *ui.Context) !void {
        const ink = theme.palette(c);
        const body = theme.surface(ui.div(c).wFull().grow(), .well, 8, null);
        defer body.end();
        _ = body.content.gap(8).p(7).clip();
        if (p.picture) |picture| {
            const image = ui.div(c).wFull().grow().clip().center();
            defer image.end();
            c.node(image.index).layout_dependent = true;
            c.addA11y(image.index, .image, "任务预览", "", false, true);
            if (c.rects.get(c.node(image.index).id)) |r| {
                const scale = @min(r.w / width, r.h / height);
                if (scale > 0) ui.texture(c, .{ .width = .{ .px = width * scale }, .height = .{ .px = height * scale } }, observe_ui.texture(picture), .{ 0, 0, 1, 1 }, 1);
            } else c.changed = true;
        }
        if (p.channels != 0) {
            const wave = ui.canvas(c, .{ .width = .fill, .height = if (p.picture == null) .fill else .{ .px = 60 } });
            const step = wave.size.w / p.peaks.len;
            for (p.peaks, 0..) |v, i| {
                const x = step * (@as(f32, @floatFromInt(i)) + 0.5);
                const mid = wave.size.h * 0.5;
                const amp = @max(0.5, mid * @min(v, 1));
                wave.line(.{ .x = x, .y = mid - amp }, .{ .x = x, .y = mid + amp }, .{ .width = @max(1, step * 0.65), .color = ink.accent });
            }
            ui.textf(c, ink.detail, "48 kHz   ·   {d} 声道   ·   100 ms", .{p.channels});
        }
        const n: usize = switch (p.value) {
            .object => p.value.object.count(),
            .array => p.value.array.items.len,
            else => return,
        };
        if (n == 0) return ui.text(c, "暂无数据", ink.detail);
        var rows = ui.list(c, .{ .count = n, .row_height = 29, .overscan = 1 });
        defer rows.end();
        while (rows.next()) |i| {
            const label = if (p.value == .object) p.value.object.keys()[i] else c.print("{d}", .{i + 1});
            const item = if (p.value == .object) p.value.object.values()[i] else p.value.array.items[i];
            const text = if (item == .string) item.string else try std.json.Stringify.valueAlloc(c.alloc(), item, .{});
            const line = ui.div(c).wFull().h(29).row().gap(10).itemsCenter().clip().tooltip(text, .{});
            defer line.end();
            ui.text(c, label, ink.detail);
            const value = ui.div(c).grow().clip().itemsEnd();
            ui.text(c, text, ink.number);
            value.end();
        }
    }
};

pub const Tasks = struct {
    key: S = "",
    resources: Resources = .{},
    cache: Arena = .init(backing),
    preview: Preview = .{},
    commit: observe_ui.Lane = .{},
    pending: observe_ui.Lane = .{},
    audition: observe_ui.Lane = .{},
    requested: i64 = -1,
    audio: Playback = .{},
    listening: bool = false,
    seconds: f64 = 0,

    pub fn deinit(self: *Tasks) void {
        self.resources.deinit();
        self.commit.cancel();
        self.pending.cancel();
        self.audition.cancel();
        self.audio.deinit();
        if (self.preview.picture) |picture| picture.release();
        backing.free(self.key);
        self.cache.deinit();
        self.* = .{ .audio = .{ .output = self.audio.output, .meter = self.audio.meter, .silent = self.audio.silent, .async_start = true } };
    }

    fn command(self: *Tasks, c: *ui.Context, session: *host.Session, space: S, key: S, op: S) !void {
        const a = c.alloc();
        const args = try j.obj(a, .{ .space = j.string(space), .job = j.string(key) });
        if (eq(op, "job.commit")) {
            if (self.commit.task != null) return error.EditPending;
            try self.commit.submit(session, op, args, false);
            c.animationFrame();
            return;
        }
        var detail: ?S = null;
        _ = try session.call(a, op, args, &detail);
        if (eq(self.key, key)) self.deinit();
        c.changed = true;
    }

    fn row(self: *Tasks, c: *ui.Context, session: *host.Session, space: S, job: V) !void {
        const ink = theme.palette(c);
        const key = try j.str(job, "job");
        const state = try j.str(job, "status");
        const stale = (try j.field(job, "stale")).bool;
        const ready = eq(state, "ready") and !stale;
        const prepared = eq(state, "prepared");
        const prepare = isPreparation(job);
        const base = (try j.field(job, "baseRevision")).integer;
        const revision = (try j.field(job, "revision")).integer;
        const prior = prepare and revision != base;
        const exported = eq(state, "exported");
        const running = eq(state, "running");
        const color = if (eq(state, "failed")) ink.error_text else if (stale) ink.selected else if (prior) ink.quiet else if (ready or prepared or running or exported) ink.accent else ink.quiet;
        ui.key(c, key);
        const card = theme.surface(ui.div(c).wFull().h(118), .panel, 8, null);
        defer card.end();
        _ = card.content.p(10).gap(6).clip();
        const head = ui.div(c).wFull().row().itemsCenter().gap(6);
        const label = try title(c, session, space, job);
        const caption = ui.div(c).grow().clip().tooltip(label, .{});
        ui.text(c, label, ink.number);
        caption.end();
        const fraction: f32 = @floatCast((try j.field(job, "progress")).float);
        ctl.led(c, color);
        ui.text(c, if (running and prepare) "预热中" else if (running) c.print("计算中 {d}%", .{@as(u32, @intFromFloat(@round(fraction * 100)))}) else if (stale) "已过期" else statusName(state), theme.tint(ink.detail, color));
        head.end();
        progressBar(c, fraction, color);
        const message = j.str(job, "staleReason") catch j.str(job, "error") catch try j.str(job, "message");
        const staged = (try j.field(job, "stagedCount")).integer;
        // A completed preparation describes the sample that ran. A later
        // revision may still reuse it, so never infer a stale output here.
        const basis = if (prior) c.print("基于修订 {d} · 当前修订 {d}", .{ base, revision }) else c.print("基于修订 {d}", .{base});
        const info = if (exported) try j.str(job, "output") else if (message.len == 0) basis else if (prepare) c.print("{s} · {s}", .{ basis, message }) else message;
        const reason = ui.div(c).wFull().h(20).row().gap(6).itemsCenter().tooltip(info, .{});
        const desc = ui.div(c).grow().clip();
        if (prepared) {
            const code: f64 = @floatFromInt((try j.field(job, "codeNs")).integer);
            const sample: f64 = @floatFromInt((try j.field(job, "sampleNs")).integer);
            const merged: S = if ((try j.field(job, "merged")).bool) "共用计算 · " else "";
            const summary = if (eq(try j.str(job, "phase"), "code"))
                c.print("{s} · {s}代码 {d:.2} ms", .{ basis, merged, code / 1e6 })
            else
                c.print("{s} · {s}代码 {d:.2} ms · 取样 {d:.2} ms", .{ basis, merged, code / 1e6, sample / 1e6 });
            ui.access.describe(c, desc.index, .{ .role = .static_text, .label = summary, .value = info, .target = .{ .id = c.print("prepare/{s}", .{key}), .scope = "tasks", .action = "prepared" } });
            ui.text(c, summary, ink.detail);
        } else if (exported) {
            const files = try j.list(try j.field(job, "files"));
            const summary = c.print("已导出 {d} 个文件", .{files.len});
            ui.access.describe(c, desc.index, .{ .role = .static_text, .label = summary, .value = info, .target = .{ .id = c.print("output/{s}", .{key}), .scope = "tasks", .action = "exported" } });
            ui.text(c, c.print("{s}  ·  {s}", .{ summary, std.fs.path.basename(info) }), ink.detail);
        } else ui.text(c, info, ink.detail);
        desc.end();
        if (staged > 0) ui.textf(c, ink.detail, "{d} 份素材", .{staged});
        reason.end();
        ui.div(c).grow().end();
        const actions = ui.div(c).row().wFull().itemsCenter().gap(6);
        defer actions.end();
        if (ready) {
            if (jobButton(c, key, "预览", "preview", "eye")) {
                self.key = try backing.dupe(u8, key);
                c.changed = true;
            }
            if (jobButton(c, key, "采纳", "commit", "checkmark")) try self.command(c, session, space, key, "job.commit");
        }
        if (exported) ui.text(c, c.print("基于修订 {d}，移除记录会保留文件", .{base}), ink.detail);
        ui.div(c).grow().end();
        if (running or eq(state, "queued")) {
            if (jobButton(c, key, "取消", "cancel", "xmark")) try self.command(c, session, space, key, "job.cancel");
        } else {
            const label_text = if (eq(state, "ready")) "丢弃结果" else "移除记录";
            if (jobButton(c, key, label_text, "discard", "trash")) try self.command(c, session, space, key, "job.discard");
        }
    }

    fn inspect(self: *Tasks, c: *ui.Context, session: *host.Session, space: S, job: V) !void {
        const ink = theme.palette(c);
        errdefer self.deinit();
        const rev = (try j.field(job, "revision")).integer;
        const area = ui.div(c).sizeFull().p(10).gap(10).clip();
        defer area.end();
        const head = ui.div(c).row().wFull().itemsCenter().gap(6);
        const back = ctl.button(c, "返回", .{ .icon = "chevron.left" }) or c.input.key == .escape;
        const label = ui.div(c).wFull().clip();
        ui.text(c, try title(c, session, space, job), ink.number);
        label.end();
        const commit = jobButton(c, self.key, "采纳", "commit", "checkmark");
        head.end();
        if (back) {
            self.deinit();
            c.changed = true;
            return;
        }
        if (commit) return self.command(c, session, space, self.key, "job.commit");
        if (self.listening) {
            if (self.audio.queue == null) {
                if (self.audition.task == null) {
                    const args = try j.obj(c.alloc(), .{ .space = j.string(space), .job = j.string(self.key) });
                    try self.audition.submit(session, "job.snapshot", args, false);
                }
                if (self.audition.poll(c)) |sample| {
                    defer sample.release();
                    if (!sample.obsolete()) {
                        const draft = try sample.result;
                        if ((try j.field(draft, "revision")).integer == rev)
                            try self.audio.pumpDraft(session, space, (try j.field(job, "id")).integer, draft, self.seconds, null);
                    }
                }
            }
            if (self.audio.queue != null) try self.audio.check();
            c.frameIn(0.01);
        }
        const timed = try @import("canvas.zig").Canvas.timedTarget(c.alloc(), session, space, try j.id(try j.field(job, "id")));
        const cursor = if (self.listening and self.audio.queue != null) self.audio.position() else self.seconds;
        if (self.preview.revision != rev or @abs(cursor - self.preview.time) >= 0.1) {
            if (self.pending.task == null) {
                var req = try j.obj(c.alloc(), .{ .width = j.int(Preview.width), .height = j.int(Preview.height), .frames = j.int(4800) });
                if (timed) try req.object.put(c.alloc(), "t", .{ .float = cursor });
                const args = try j.obj(c.alloc(), .{ .space = j.string(space), .job = j.string(self.key), .request = req });
                try self.pending.submit(session, "job.observe", args, true);
                self.requested = rev;
            }
            if (self.pending.poll(c)) |sample| {
                defer sample.release();
                if (self.requested == rev and !sample.obsolete()) {
                    if (self.preview.picture) |picture| picture.release();
                    _ = self.cache.reset(.free_all);
                    self.preview = .{};
                    const t = if (j.get(try j.field(sample.args, "request"), "t")) |v| v.float else 0;
                    try self.preview.capture(self.cache.allocator(), sample, rev, t);
                } else c.frameIn(0);
            }
        }
        try self.preview.draw(c);
        if (!timed) return;
        const controls = ui.div(c).row().wFull().gap(6).itemsCenter();
        defer controls.end();
        const prev = button(c, "−1 秒", false);
        const next = button(c, "+1 秒", false);
        ui.textf(c, ink.number, "{d:.2} s", .{cursor});
        ui.div(c).grow().end();
        const toggle = self.preview.channels != 0 and self.audio.output != null and button(c, if (self.listening) "停止" else "试听", false);
        if (prev or next or toggle) {
            self.pending.cancel();
            self.audition.cancel();
            self.audio.stop();
            self.seconds = @max(0, cursor + @as(f64, if (prev) -1 else if (next) 1 else 0));
            self.listening = toggle and !self.listening;
            self.preview.revision = -1;
            c.changed = true;
        }
    }

    pub fn show(self: *Tasks, c: *ui.Context, session: *host.Session, space: S) !void {
        const ink = theme.palette(c);
        const a = c.alloc();
        var detail: ?S = null;
        if (self.commit.poll(c)) |done| {
            defer done.release();
            _ = try done.result;
            if (eq(self.key, try j.str(done.args, "job"))) self.deinit();
            c.changed = true;
        }
        ui.key(c, c.print("tasks/{s}", .{space}));
        const panel = ui.div(c).sizeFull().clip().bg(ink.dark);
        defer panel.end();
        if (self.resources.open) return self.resources.show(c, session);
        const result = try session.call(a, "job.list", try j.obj(a, .{ .space = j.string(space) }), &detail);
        const jobs = try j.list(try j.field(result, "jobs"));
        if (self.key.len != 0) {
            for (jobs) |job| {
                if (!eq(try j.str(job, "job"), self.key)) continue;
                if (eq(try j.str(job, "status"), "ready") and !(try j.field(job, "stale")).bool)
                    return self.inspect(c, session, space, job);
            }
            self.deinit();
        }
        // Keep the public list in submission order. New speculative samples
        // go below author actions without moving their rows or changing IDs.
        const order = try a.alloc(usize, jobs.len);
        var actions: usize = 0;
        var end = jobs.len;
        for (jobs, 0..) |job, i| {
            if (isPreparation(job)) {
                end -= 1;
                order[end] = i;
            } else {
                order[actions] = i;
                actions += 1;
            }
        }
        std.mem.reverse(usize, order[0..actions]);
        const bar = ui.div(c).wFull().h(44).px(8).row().itemsCenter();
        ui.textf(c, ink.section, "后台操作  {d}", .{actions});
        if (actions < jobs.len) ui.textf(c, ink.detail, "    预热  {d}", .{jobs.len - actions});
        ui.div(c).grow().end();
        self.resources.open = ctl.button(c, "运行资源", .{ .icon = "speedometer", .target = ctl.target("runtime", "resources") });
        bar.end();
        if (self.resources.open) return;
        if (jobs.len == 0) {
            const empty = ui.div(c).wFull().grow().center().gap(8);
            defer empty.end();
            ctl.tile(c, "clock", 50, false);
            ui.text(c, "暂无后台任务", ink.title);
            return;
        }
        for (jobs) |job| {
            const status = try j.str(job, "status");
            if (eq(status, "queued") or eq(status, "running")) {
                c.frameIn(0.1);
                break;
            }
        }
        ui.key(c, "queue");
        var rows = ui.list(c, .{ .count = jobs.len, .row_height = 118, .gap = 8, .overscan = 1, .padding = .all(8) });
        defer rows.end();
        while (rows.next()) |i| try self.row(c, session, space, jobs[order[i]]);
    }
};
