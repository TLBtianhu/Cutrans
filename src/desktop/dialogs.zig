//! Window-owned, asynchronous system sheets. A frame only queues the request.
//! The sheet begins after releasing Session. Completion only copies the answer
//! and schedules a frame. No callback borrows an Editor or package pointer.
const std = @import("std");
const nui = @import("nanoui");
const j = @import("session").j;
const bindings = @import("inspector").bindings;
const dialog = nui.dialog;
const S = j.S;

pub const Action = enum {
    import_env,
    name_env,
    export_env,
    create,
    rename,
    material,
    field,
    import_asset,
    export_asset,
    export_job,
    save_as,
    install_files,
    install_folder,
    repository,
};

const Sheet = union(enum) {
    pick: dialog.OpenOptions,
    save: dialog.SaveOptions,
    text: dialog.PromptOptions,
};

pub const Scope = struct {
    space: S = "",
    observer: S = "",
    active: i64 = 0,
    revision: i64 = -1,
};

fn strings(a: j.A, src: []const S) ![]const S {
    const paths = try a.alloc(S, src.len);
    for (paths, src) |*to, from| to.* = try a.dupe(u8, from);
    return paths;
}

pub const Answer = struct {
    memory: std.heap.ArenaAllocator = .init(std.heap.page_allocator),
    action: Action,
    arg: S,
    scope: Scope,
    values: []const S = &.{},
    field: ?bindings.Field = null,
    job: ?j.V = null,
    fixed_args: bool = false,
    failure: ?anyerror = null,

    pub fn deinit(self: *Answer) void {
        self.memory.deinit();
    }
};

pub const Dialogs = struct {
    window: ?*nui.Window = null,
    owner: ?*anyopaque = null,
    scope: ?*const fn (*anyopaque) Scope = null,
    request: ?Answer = null,
    queued: ?Sheet = null,
    ready: bool = false,

    pub fn deinit(self: *Dialogs) void {
        if (self.request) |*req| req.deinit();
        self.* = .{};
    }

    fn begin(self: *Dialogs, action: Action, arg: S) !j.A {
        if (self.request != null) return error.DialogBusy;
        if (self.window == null) return error.OwnerClosed;
        const source = self.scope.?(self.owner.?);
        self.request = .{ .action = action, .arg = "", .scope = source };
        errdefer self.discard();
        const req = &self.request.?;
        const a = req.memory.allocator();
        req.arg = try a.dupe(u8, arg);
        req.scope.space = try a.dupe(u8, source.space);
        req.scope.observer = try a.dupe(u8, source.observer);
        return a;
    }

    fn discard(self: *Dialogs) void {
        if (self.request) |*req| req.deinit();
        self.request = null;
        self.queued = null;
        self.ready = false;
    }

    pub fn open(self: *Dialogs, action: Action, arg: S, options: dialog.OpenOptions) !void {
        const a = try self.begin(action, arg);
        errdefer self.discard();
        self.queued = .{ .pick = options };
        const opts = &self.queued.?.pick;
        opts.directory = try a.dupe(u8, options.directory);
    }

    pub fn asset(self: *Dialogs, field: bindings.Field, revision: u64) !void {
        try self.open(.field, "", .{ .title = "选择要导入的素材", .button = "导入" });
        errdefer self.discard();
        const req = &self.request.?;
        const a = req.memory.allocator();
        const targets = try a.alloc(bindings.Target, field.targets.len);
        for (targets, field.targets) |*to, from| {
            to.* = .{
                .path = try a.dupe(u8, from.path),
                .value = try j.clone(a, from.value),
                .dependents = try strings(a, from.dependents),
            };
        }
        // Field.patches needs only the numeric bounds and original keyed
        // targets. The panel and its schema can be gone by completion.
        req.field = .{ .name = "", .title = "", .kind = field.kind, .min = field.min, .max = field.max, .targets = targets };
        req.scope.revision = @intCast(revision);
    }

    pub fn save(self: *Dialogs, action: Action, options: dialog.SaveOptions) !void {
        _ = try self.begin(action, options.name);
        self.queued = .{ .save = options };
        self.queued.?.save.name = self.request.?.arg;
    }

    pub fn exportJob(self: *Dialogs, payload: j.V, fixed: bool, options: dialog.SaveOptions) !void {
        try self.save(.export_job, options);
        errdefer self.discard();
        const req = &self.request.?;
        req.job = try j.clone(req.memory.allocator(), payload);
        req.fixed_args = fixed;
        req.scope.revision = try j.number(try j.field(payload, "revision"));
    }

    pub fn prompt(self: *Dialogs, action: Action, arg: S, title: S, initial: S) !void {
        const a = try self.begin(action, arg);
        errdefer self.discard();
        self.queued = .{ .text = .{ .title = title, .initial = try a.dupe(u8, initial), .ok = "确定", .cancel = "取消" } };
    }

    pub fn present(self: *Dialogs) void {
        const sheet = self.queued orelse return;
        self.queued = null;
        const win = self.window orelse return self.discard();
        const shown = switch (sheet) {
            .pick => |opts| dialog.openSheet(win, opts, .{ .ctx = self, .func = picked }),
            .save => |opts| dialog.saveSheet(win, opts, .{ .ctx = self, .func = saved }),
            .text => |opts| dialog.promptSheet(win, opts, .{ .ctx = self, .func = entered }),
        };
        shown catch |err| self.finish(&.{}, err);
    }

    fn picked(ctx: ?*anyopaque, response: dialog.OpenResult) void {
        const self: *Dialogs = @ptrCast(@alignCast(ctx.?));
        self.finish(if (response == .paths) response.paths else &.{}, null);
    }

    fn saved(ctx: ?*anyopaque, response: dialog.SaveResult) void {
        const self: *Dialogs = @ptrCast(@alignCast(ctx.?));
        self.finish(if (response == .path) &.{response.path} else &.{}, null);
    }

    fn entered(ctx: ?*anyopaque, response: dialog.PromptResult) void {
        const self: *Dialogs = @ptrCast(@alignCast(ctx.?));
        self.finish(if (response == .submitted) &.{response.submitted} else &.{}, null);
    }

    fn finish(self: *Dialogs, paths: []const S, err: ?anyerror) void {
        const req = if (self.request) |*req| req else return;
        req.failure = err;
        req.values = strings(req.memory.allocator(), paths) catch |e| blk: {
            req.failure = e;
            break :blk &.{};
        };
        self.ready = true;
        if (self.window) |w| if (w.surface) |s| s.ctx.requestFrameFromAnyThread();
    }

    pub fn take(self: *Dialogs) ?Answer {
        if (!self.ready) return null;
        const answer = self.request;
        self.request = null;
        self.ready = false;
        return answer;
    }
};
