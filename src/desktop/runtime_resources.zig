//! The task panel and attached clients use the same process-wide commands.
//! Keep just one completed snapshot while this page is visible.
const std = @import("std");
const ui = @import("nanoui").ui;
const theme = @import("inspector").theme;
const ctl = @import("controls.zig");
const observe = @import("observation.zig");
const host = @import("session");
const j = host.j;
const V = j.V;
const S = j.S;

const row_height = 174;
const page_size = 16;
const Page = enum { overview, instances, memory };
const Cleanup = enum { shrink, trim };
const Feedback = union(Cleanup) {
    shrink: struct { count: u64, bytes: u64 },
    trim: struct { count: u64, device: bool },

    fn text(self: Feedback, c: *ui.Context) S {
        return switch (self) {
            .shrink => |x| if (x.count == 0)
                "当前没有可收缩的闲置实例"
            else
                c.print("已通知 {d} 个闲置实例收缩，账面占用减少 {Bi:.1}", .{ x.count, x.bytes }),
            .trim => |x| c.print("上次清理释放了 {d} 个实例{s}", .{ x.count, if (x.device) "，已请求关闭设备" else "" }),
        };
    }
};

pub const Panel = struct {
    open: bool = false,
    page: Page = .overview,
    pending: observe.Lane = .{},
    cleanup: observe.Lane = .{},
    sample: ?*observe.Request = null,
    refresh: f64 = 0,
    action: Cleanup = .trim,
    feedback: ?Feedback = null,
    stale: bool = false,
    history: std.ArrayList(i64) = .empty,
    provider: [180]u8 = undefined,
    provider_len: usize = 0,
    instance_id: ?i64 = null,

    pub fn deinit(self: *Panel) void {
        self.pending.cancel();
        self.cleanup.cancel();
        if (self.sample) |r| r.release();
        self.history.deinit(std.heap.c_allocator);
        self.* = .{};
    }

    fn args(self: *Panel, a: j.A) !V {
        if (self.page != .instances) return j.empty;
        var query = try j.obj(a, .{ .limit = j.int(page_size), .after = j.int(self.history.getLastOrNull() orelse 0) });
        if (self.provider_len != 0) try query.object.put(a, "provider", j.string(self.provider[0..self.provider_len]));
        if (self.instance_id) |id| try query.object.put(a, "instance", j.int(id));
        return j.obj(a, .{ .instances = query });
    }

    fn filter(self: *Panel, name: S, id: ?i64) void {
        @memcpy(self.provider[0..name.len], name);
        self.provider_len = name.len;
        self.instance_id = id;
        self.history.clearRetainingCapacity();
        self.stale = true;
    }

    fn update(self: *Panel, c: *ui.Context, session: *host.Session, action: ?Cleanup) !void {
        // A slow destructor can hold a trim request. Continue sampling resources
        // on a separate lane and discard any pre-completion read after the trim.
        if (action) |op| {
            const command = switch (op) {
                .shrink => try j.obj(c.alloc(), .{ .level = j.string("warning") }),
                .trim => j.empty,
            };
            try self.cleanup.submit(session, "runtime.trim", command, false);
            self.action = op;
            self.feedback = null;
        }
        if (self.stale) {
            self.pending.cancel();
            if (self.sample) |r| r.release();
            self.sample = null;
            self.refresh = 0;
            self.stale = false;
        }
        if (self.pending.task == null and c.time >= self.refresh)
            try self.pending.submit(session, "runtime.resources", try self.args(c.alloc()), false);
        const finished = self.cleanup.poll(c);
        const done = finished orelse self.pending.poll(c) orelse return;
        errdefer done.release();
        const report = try done.result;
        if (finished != null) {
            self.pending.cancel();
            if (self.page == .instances) self.stale = true;
            self.feedback = switch (self.action) {
                .shrink => .{ .shrink = .{
                    .count = try count(report, "shrunk"),
                    .bytes = try count(report, "shrunkBytes"),
                } },
                .trim => .{ .trim = .{
                    .count = try count(report, "trimmed"),
                    .device = (try j.field(report, "deviceTrimRequested")).bool,
                } },
            };
        }
        if (self.sample) |r| r.release();
        self.sample = done;
        self.refresh = c.time + 0.25;
        c.changed = true;
    }

    pub fn show(self: *Panel, c: *ui.Context, session: *host.Session) !void {
        const ink = theme.palette(c);
        const area = ui.div(c).sizeFull().p(10).gap(7).clip();
        defer area.end();
        const bar = ui.div(c).wFull().row().itemsCenter().gap(6);
        const back = ctl.button(c, "返回任务", .{ .icon = "chevron.left", .target = ctl.target("runtime", "back") });
        ui.text(c, "运行资源", ink.title);
        ui.div(c).grow().end();
        const busy = self.cleanup.task != null;
        const shrink = ctl.button(c, if (busy and self.action == .shrink) "收缩中" else "收缩", .{
            .identity = "shrink",
            .enabled = !busy,
            .target = ctl.target("runtime", "shrink"),
        });
        const trim = ctl.button(c, if (busy and self.action == .trim) "清理中…" else "清理闲置", .{
            .identity = "trim",
            .enabled = !busy,
            .target = ctl.target("runtime", "trim"),
        });
        bar.end();
        if (back or c.input.key == .escape) {
            self.deinit();
            c.changed = true;
            return;
        }
        try self.update(c, session, if (shrink) .shrink else if (trim) .trim else null);
        if (self.pending.task == null) c.frameIn(@floatCast(@max(0, self.refresh - c.time)));
        if (self.feedback) |last| {
            const feedback = last.text(c);
            const note = ui.div(c).wFull().clip();
            ui.access.describe(c, note.index, .{ .role = .static_text, .label = feedback, .target = ctl.target("runtime", "result") });
            ui.text(c, feedback, theme.tint(ink.detail, ink.accent));
            note.end();
        } else ui.text(c, "收缩和清理作用于整个进程，筛选仅影响显示。", ink.detail);

        const tabs = ui.div(c).row().wFull().itemsCenter().gap(4);
        inline for (.{ Page.overview, Page.instances, Page.memory }, .{ "概览", "实例明细", "调用与缓存" }) |page, label| {
            if (ctl.button(c, label, .{ .tab = true, .selected = self.page == page, .target = ctl.target("runtime", @tagName(page)) })) {
                if ((self.page == .instances) != (page == .instances)) self.stale = true;
                self.page = page;
            }
        }
        tabs.end();
        const sample = self.sample orelse return ui.text(c, "正在读取…", ink.body);
        const report = try sample.result;
        ui.key(c, @tagName(self.page));
        if (self.page == .instances) {
            if (self.stale) return ui.text(c, "正在读取…", ink.body);
            return self.details(c, report);
        }
        const body = ui.div(c).wFull().grow().gap(8).pr(8).scrollY();
        defer body.end();
        if (self.page == .memory) return memory(c, report);
        try pressure(c, report);
        try summary(c, report);
        try device(c, try j.field(report, "device"));
    }

    fn details(self: *Panel, c: *ui.Context, report: V) !void {
        const ink = theme.palette(c);
        const page = try j.field(report, "entryPage");
        const entries = try j.list(try j.field(report, "entries"));
        const offset = try count(page, "offset");
        const total = try count(page, "total");
        const after = try j.field(page, "nextAfter");
        const filtered = self.provider_len != 0 or self.instance_id != null;
        const heading = ui.div(c).row().wFull().itemsCenter().gap(4);
        const scope = if (self.instance_id) |id| c.print("#{d}", .{id}) else self.provider[0..self.provider_len];
        const range = if (entries.len == 0) c.print("0 / {d}", .{total}) else c.print("{d}–{d} / {d}", .{ offset + 1, offset + entries.len, total });
        if (filtered) {
            if (ctl.button(c, "全部", .{ .target = ctl.target("runtime", "reset") })) self.filter("", null);
            const text = ui.div(c).grow().clip().tooltip(scope, .{});
            ui.text(c, scope, ink.detail);
            text.end();
        } else ui.div(c).grow().end();
        const meter = ui.div(c);
        describe(c, meter, "range", "实例范围", c.print("{s} {s}", .{ scope, range }));
        ui.text(c, range, ink.number);
        meter.end();
        if (ctl.button(c, "上一页", .{ .enabled = self.history.items.len != 0, .target = ctl.target("runtime", "previous") })) {
            _ = self.history.pop();
            self.stale = true;
        }
        if (ctl.button(c, "下一页", .{ .enabled = after == .integer, .target = ctl.target("runtime", "next") })) {
            try self.history.append(std.heap.c_allocator, after.integer);
            self.stale = true;
        }
        heading.end();
        if (entries.len == 0) {
            const empty = if (self.history.items.len != 0) "本页已空，可返回上一页" else if (filtered) "未找到匹配的实例" else "当前没有插件实例";
            return ui.text(c, empty, ink.detail);
        }
        ui.key(c, c.print("rows/{d}", .{self.history.getLastOrNull() orelse 0}));
        var rows = ui.list(c, .{ .count = entries.len, .row_height = row_height, .gap = 7, .overscan = 1, .padding = .{ .right = 8 } });
        defer rows.end();
        while (rows.next()) |i| try instance(self, c, entries[i], i);
    }

    fn summary(c: *ui.Context, report: V) !void {
        const ink = theme.palette(c);
        const panel = theme.surface(ui.div(c).wFull(), .panel, 8, null);
        defer panel.end();
        _ = panel.content.p(10).gap(6);
        const usage = c.print("实例 {Bi:.1}   /   预算 {Bi:.1}", .{ try count(report, "bytes"), try count(report, "budgetBytes") });
        const total = ui.div(c).wFull().row().itemsCenter().gap(6);
        describe(c, total, "usage", "实例占用与保留预算", usage);
        ui.text(c, usage, ink.number);
        ui.div(c).grow().end();
        ui.textf(c, ink.detail, "峰值 {Bi:.1}", .{try count(report, "peakBytes")});
        total.end();

        const states = ui.div(c).wFull().gap(4);
        const active = c.print("使用中 {d}", .{try count(report, "active")});
        const idle = c.print("闲置 {d}", .{try count(report, "idle")});
        const creating = c.print("创建中 {d}", .{try count(report, "creating")});
        const destroying = c.print("销毁中 {d}", .{try count(report, "destroying")});
        const shrinking = c.print("收缩中 {d}", .{try count(report, "shrinking")});
        const shrinking_bytes = try count(report, "shrinkingBytes");
        const active_bytes = try count(report, "activeBytes");
        const creating_bytes = try count(report, "creatingBytes");
        const destroying_bytes = try count(report, "destroyingBytes");
        const idle_bytes = try count(report, "idleBytes");
        describe(c, states, "summary", "实例状态与占用", c.print("{s} {Bi:.1} · {s} {Bi:.1} · {s} {Bi:.1} · {s} {Bi:.1} · {s} {Bi:.1}", .{
            active, active_bytes, idle, idle_bytes, creating, creating_bytes, destroying, destroying_bytes, shrinking, shrinking_bytes,
        }));
        pair(c, active, amount(c, active_bytes), idle, amount(c, idle_bytes));
        pair(c, creating, amount(c, creating_bytes), destroying, amount(c, destroying_bytes));
        if (try count(report, "shrinking") != 0)
            ui.textf(c, ink.detail, "{s}   ·   {Bi:.1}", .{ shrinking, shrinking_bytes });
        states.end();
        ctl.divider(c);
        const scales = try Sources.read(c, report);
        const breakdown = ui.div(c).wFull().gap(4);
        describe(c, breakdown, "sources", "实例占用来源", scales.caption(c));
        scales.draw(c);
        if (try count(report, "unknownCount") != 0) ui.text(c, "总量包含估计值，未知项只计个数。", ink.detail);
        breakdown.end();

        ctl.divider(c);
        const counters = ui.div(c).wFull().gap(4);
        const events = c.print("累计申请 {d}   ·   创建 {d}   ·   复用 {d}   ·   释放 {d}", .{
            try count(report, "requests"), try count(report, "creates"), try count(report, "hits"), try count(report, "destroys"),
        });
        ui.text(c, events, ink.detail);
        const cancelled = try count(report, "cancelled");
        if (cancelled != 0) {
            const text = c.print("取消申请 {d} 次", .{cancelled});
            ui.text(c, text, ink.detail);
            describe(c, counters, "counters", "累计申请", c.print("{s}   ·   {s}", .{ events, text }));
        } else describe(c, counters, "counters", "累计申请", events);
        counters.end();
        const failed = try count(report, "failures");
        const rejected = try count(report, "rejected");
        if (failed != 0 or rejected != 0) ui.textf(c, theme.tint(ink.detail, ink.error_text), "创建失败 {d} 次   ·   拒绝借用 {d} 次", .{ failed, rejected });
        const denied = try count(report, "allocationDenied");
        if (denied != 0) ui.textf(c, theme.tint(ink.detail, ink.error_text), "实例内存申请被拒 {d} 次", .{denied});
    }
};

fn count(value: V, key: S) !u64 {
    return @intCast(try j.number(try j.field(value, key)));
}

fn describe(c: *ui.Context, box: ui.Div, comptime id: S, label: S, value: S) void {
    ui.access.describe(c, box.index, .{ .role = .static_text, .label = label, .value = value, .target = ctl.target("runtime", id) });
}

fn amount(c: *ui.Context, bytes: u64) S {
    return c.print("{Bi:.1}", .{bytes});
}

fn pressure(c: *ui.Context, report: V) !void {
    const ink = theme.palette(c);
    const data = try j.field(report, "pressure");
    const level = try j.str(data, "level");
    const status: S = if (!(try j.field(data, "monitoring")).bool) "未监测" else if (j.eq(level, "normal")) "正常" else if (j.eq(level, "warning")) "偏高" else if (j.eq(level, "critical")) "过高" else "未知";
    const bytes = try j.field(data, "processBytes");
    const usage = if (bytes == .integer) amount(c, @intCast(bytes.integer)) else "—";
    const title = c.print("系统内存压力 {s}", .{status});
    const process = c.print("进程内存占用 {s}", .{usage});
    const saved = c.print("累计收缩 {d} 次   ·   实例占用减少 {Bi:.1}", .{ try count(report, "shrinks"), try count(report, "shrinkBytes") });
    const panel = theme.surface(ui.div(c).wFull(), .panel, 8, null);
    defer panel.end();
    _ = panel.content.p(10).gap(5);
    describe(c, panel.content, "pressure", "内存压力与收缩", c.print("{s} · {s} · {s}", .{ title, process, saved }));
    const line = ui.div(c).wFull().row().itemsCenter().gap(6);
    ui.text(c, title, theme.tint(ink.section, if (j.eq(level, "critical")) ink.error_text else ink.text));
    ui.div(c).grow().end();
    ui.text(c, process, ink.number);
    line.end();
    ui.text(c, saved, ink.detail);
    ui.text(c, "实例释放后，系统可能保留内存以供复用。", ink.detail);
}

fn pair(c: *ui.Context, left: S, a: S, right: S, b: S) void {
    const ink = theme.palette(c);
    const line = ui.div(c).wFull().row().gap(16);
    defer line.end();
    for ([_]S{ left, right }, [_]S{ a, b }) |label, value| {
        const cell = ui.div(c).grow().row().itemsCenter().gap(4).clip();
        ui.text(c, label, ink.detail);
        ui.div(c).grow().end();
        ui.text(c, value, ink.number);
        cell.end();
    }
}

const Sources = struct {
    managed: S,
    known: S,
    estimated: S,
    unknown: S,

    fn read(c: *ui.Context, data: V) !Sources {
        return .{
            .managed = amount(c, try count(data, "managedBytes")),
            .known = amount(c, try count(data, "knownBytes")),
            .estimated = amount(c, try count(data, "estimatedBytes")),
            .unknown = c.print("{d} 项", .{try count(data, "unknownCount")}),
        };
    }

    fn caption(self: Sources, c: *ui.Context) S {
        return c.print("分配器 {s} · 外部已知 {s} · 外部估计 {s} · 未知 {s}", .{ self.managed, self.known, self.estimated, self.unknown });
    }

    fn draw(self: Sources, c: *ui.Context) void {
        pair(c, "分配器", self.managed, "外部已知", self.known);
        pair(c, "外部估计", self.estimated, "未知", self.unknown);
    }
};

fn memory(c: *ui.Context, report: V) !void {
    const ink = theme.palette(c);
    inline for (.{ "scratch", "detached" }, .{ "调用临时内存", "移交后仍在用" }) |key, title| {
        const pool = try j.field(report, key);
        const scales = try Sources.read(c, pool);
        const transient = theme.surface(ui.div(c).wFull(), .panel, 8, null);
        _ = transient.content.p(10).gap(6);
        const use = c.print("当前 {Bi:.1}   ·   峰值 {Bi:.1}", .{ try count(pool, "bytes"), try count(pool, "peakBytes") });
        describe(c, transient.content, key, title, c.print("{s} · {s}", .{ use, scales.caption(c) }));
        ui.text(c, title, ink.section);
        ui.text(c, use, ink.body);
        scales.draw(c);
        transient.end();
    }

    const cache = try j.field(report, "cache");
    const panel = theme.surface(ui.div(c).wFull(), .panel, 8, null);
    defer panel.end();
    _ = panel.content.p(10).gap(6);
    const cache_line = c.print("当前 {Bi:.1}   /   预算 {Bi:.1}", .{ try count(cache, "currentBytes"), try count(cache, "limitBytes") });
    const heading = ui.div(c).wFull().gap(4);
    const table = amount(c, try count(cache, "tableBytes"));
    const in_flight = amount(c, try count(cache, "inFlightBytes"));
    describe(c, heading, "cache", "投影缓存", c.print("{s} · 表内 {s} · 在途 {s}", .{ cache_line, table, in_flight }));
    ui.text(c, "投影缓存", ink.section);
    ui.text(c, cache_line, ink.body);
    heading.end();
    pair(c, "缓存表内", table, "在途", in_flight);
    pair(c, "峰值", amount(c, try count(cache, "peakBytes")), "单空间上限", amount(c, try count(cache, "spaceLimitBytes")));
    ctl.divider(c);
    const output = c.print("当前 {Bi:.1}   ·   峰值 {Bi:.1}", .{ try count(cache, "outputBytes"), try count(cache, "outputPeakBytes") });
    const shared = c.print("{Bi:.1} 与投影缓存共用，合并后 {Bi:.1}", .{ try count(cache, "sharedBytes"), try count(cache, "uniqueBytes") });
    const buffers = ui.div(c).wFull().gap(4);
    describe(c, buffers, "output", "输出缓冲", c.print("{s}   ·   {s}", .{ output, shared }));
    ui.text(c, "输出缓冲", ink.section);
    ui.text(c, output, ink.body);
    ui.text(c, shared, ink.detail);
    buffers.end();
}

fn deviceState(state: S, streams: u64) S {
    if (j.eq(state, "closed")) return "已关闭";
    if (j.eq(state, "opening")) return "打开中";
    if (j.eq(state, "starting")) return "启动中";
    if (j.eq(state, "running")) return if (streams == 0) "空闲" else "运行中";
    if (j.eq(state, "closing")) return "关闭中";
    if (j.eq(state, "failed")) return "启动失败";
    return state;
}

fn device(c: *ui.Context, data: V) !void {
    const ink = theme.palette(c);
    const panel = theme.surface(ui.div(c).wFull(), .panel, 8, null);
    defer panel.end();
    _ = panel.content.p(10).gap(5).clip();
    const state = try j.str(data, "state");
    const streams = try count(data, "streams");
    const text = c.print("{s}   ·   {d} 路播放   ·   {d} 次回调", .{ deviceState(state, streams), streams, try count(data, "callbacks") });
    const line = ui.div(c).wFull().row().itemsCenter().gap(8).clip();
    describe(c, line, "device", "音频设备", text);
    ui.text(c, "音频设备", ink.section);
    ui.text(c, text, ink.body);
    line.end();
    const first = j.get(data, "firstCallbackNs") orelse V.null;
    const timing = if (first == .integer) c.print("{d:.1} ms", .{@as(f64, @floatFromInt(first.integer)) / 1e6}) else "—";
    ui.textf(c, ink.detail, "启动 {d} 次   ·   关闭 {d} 次   ·   本次首回调 {s}", .{ try count(data, "starts"), try count(data, "closes"), timing });
    const err = j.str(data, "error") catch "";
    if (err.len != 0) ui.text(c, err, theme.tint(ink.detail, ink.error_text));
}

fn instanceState(state: S) S {
    if (j.eq(state, "active")) return "使用中";
    if (j.eq(state, "creating")) return "创建中";
    if (j.eq(state, "destroying")) return "销毁中";
    if (j.eq(state, "shrinking")) return "收缩中";
    if (j.eq(state, "idle")) return "闲置";
    return state;
}

fn instance(panel: *Panel, c: *ui.Context, entry: V, i: usize) !void {
    const ink = theme.palette(c);
    const id = try j.number(try j.field(entry, "instance"));
    const provider = try j.str(entry, "provider");
    ui.key(c, c.print("instance/{d}", .{id}));
    const row = theme.surface(ui.div(c).wFull().h(row_height), .panel, 7, null);
    defer row.end();
    _ = row.content.p(10).gap(6).clip();
    const scales = try Sources.read(c, entry);
    const state = try j.str(entry, "status");
    const title = c.print("#{d}  {s} / {s}", .{ id, provider, try j.str(entry, "kind") });
    const digest = try j.str(entry, "digest");
    const full = c.print("{s} · {s}", .{ title, digest });
    const line = ui.div(c).wFull().row().itemsCenter().gap(6);
    const caption = ui.div(c).grow().clip().tooltip(full, .{});
    ui.text(c, title, ink.section);
    caption.end();
    ui.text(c, instanceState(state), theme.tint(ink.detail, if (j.eq(state, "idle")) ink.quiet else ink.accent));
    if (ctl.button(c, "同包", .{ .target = .{ .id = c.print("runtime/provider/{d}", .{id}), .scope = "runtime", .action = "provider" } }))
        panel.filter(provider, null);
    if (ctl.button(c, "单项", .{ .target = .{ .id = c.print("runtime/only/{d}", .{id}), .scope = "runtime", .action = "only" } }))
        panel.filter("", id);
    line.end();
    const mode = if (j.eq(try j.str(entry, "mode"), "shared")) "共享" else "独占";
    const use = c.print("{s}   ·   {d} 份借用   ·   {Bi:.1}", .{ mode, try count(entry, "leases"), try count(entry, "bytes") });
    const info = ui.div(c).wFull().row().itemsCenter().gap(8).tooltip(full, .{});
    ui.text(c, use, ink.body);
    ui.div(c).grow().end();
    ui.textf(c, ink.detail, "版本 {s}", .{digest[0..@min(10, digest.len)]});
    info.end();
    const creation = c.print("创建耗时 {d:.2} ms   ·   已复用 {d} 次", .{
        @as(f64, @floatFromInt(try count(entry, "createNs"))) / 1e6, try count(entry, "hits"),
    });
    if (!j.eq(state, "creating")) ui.text(c, creation, ink.detail);
    const pool = try j.field(entry, "pool");
    const native = if (pool == .null) "" else c.print("池内在用 {Bi:.1} · 空闲 {Bi:.1} · 可收缩 {Bi:.1}", .{
        try count(pool, "activeBytes"), try count(pool, "idleBytes"), try count(pool, "reclaimableBytes"),
    });
    ui.access.describe(c, caption.index, .{
        .role = .static_text,
        .label = full,
        .value = c.print("{s} · {s} · {s}{s}{s}", .{ instanceState(state), use, scales.caption(c), if (pool == .null) "" else " · ", native }),
        .target = .{ .id = c.print("runtime/instance/{d}", .{i}), .scope = "runtime", .action = "instance" },
    });
    ctl.divider(c);
    scales.draw(c);
    if (pool != .null) {
        const note = c.print("库报告的第 {d} 次读数，可能包含上方已计量的分配。", .{try count(pool, "reports")});
        const detail = ui.div(c).wFull().clip().tooltip(note, .{});
        ui.text(c, native, theme.tint(ink.detail, ink.accent));
        detail.end();
    }
}
