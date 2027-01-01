//! The process owns one notification source, even with several sessions.
//! No window, run loop, polling thread or session pointer is involved.
const std = @import("std");
const mac = @import("builtin").os.tag == .macos;
pub const Level = enum(u8) { normal, warning, critical };
const Handle = *anyopaque;
const Handler = *const fn (?Handle) callconv(.c) void;
extern "c" var _dispatch_source_type_memorypressure: opaque {};
extern "c" fn dispatch_source_create(kind: *const anyopaque, handle: usize, mask: usize, queue: ?Handle) ?Handle;
extern "c" fn dispatch_source_set_event_handler_f(s: Handle, f: Handler) void;
extern "c" fn dispatch_source_set_cancel_handler_f(s: Handle, f: Handler) void;
extern "c" fn dispatch_set_context(s: Handle, ctx: ?Handle) void;
extern "c" fn dispatch_source_get_data(s: Handle) usize;
extern "c" fn dispatch_resume(s: Handle) void;
extern "c" fn dispatch_source_cancel(s: Handle) void;
extern "c" fn dispatch_release(s: Handle) void;
extern "c" fn malloc_zone_pressure_relief(zone: ?Handle, goal: usize) usize;
extern "c" fn proc_pid_rusage(pid: c_int, flavor: c_int, buffer: *Usage) c_int;
extern "c" fn getpid() c_int;

// Darwin RUSAGE_INFO_V0. Use the physical footprint field, not resident size.
const Usage = extern struct {
    uuid: [16]u8,
    user: u64,
    system: u64,
    idle: u64,
    interrupts: u64,
    pageins: u64,
    wired: u64,
    resident: u64,
    footprint: u64,
    start: u64,
    exit: u64,
};

pub fn footprint() ?u64 {
    if (!mac) return null;
    var usage: Usage = undefined;
    if (proc_pid_rusage(getpid(), 0, &usage) != 0) return null;
    return usage.footprint;
}

// This is an allocator's answer, not an estimate of what the OS charged back.
pub fn relief() ?usize {
    if (!mac) return null;
    return malloc_zone_pressure_relief(null, 0);
}

const io = std.Io.Threaded.global_single_threaded.io();
var gate: std.Io.Mutex = .init;
var users: usize = 0;
var source: ?Handle = null;
var drained: std.Io.Event = .unset;
var notify: *const fn (Level) void = undefined;
var listening = std.atomic.Value(bool).init(false);

pub fn available() bool {
    return listening.load(.acquire);
}
fn receive(context: ?Handle) callconv(.c) void {
    const flags = dispatch_source_get_data(context.?);
    notify(if (flags & 4 != 0) .critical else if (flags & 2 != 0) .warning else .normal);
}
fn done(_: ?Handle) callconv(.c) void {
    drained.set(io);
}
pub fn start(callback: *const fn (Level) void) void {
    if (!mac) return;
    gate.lockUncancelable(io);
    defer gate.unlock(io);
    users += 1;
    if (users != 1) return;
    const s = dispatch_source_create(&_dispatch_source_type_memorypressure, 0, 1 | 2 | 4, null) orelse return;
    source = s;
    drained = .unset;
    notify = callback;
    dispatch_set_context(s, s);
    dispatch_source_set_event_handler_f(s, receive);
    dispatch_source_set_cancel_handler_f(s, done);
    listening.store(true, .release);
    dispatch_resume(s);
}
pub fn stop() void {
    if (!mac) return;
    gate.lockUncancelable(io);
    defer gate.unlock(io);
    users -= 1;
    if (users != 0) return;
    const s = source orelse return;
    dispatch_source_cancel(s);
    // The cancel handler follows the last event handler. No borrowed plugin
    // code, pressure callback or previous-generation state survives this point.
    drained.waitUncancelable(io);
    dispatch_release(s);
    source = null;
    listening.store(false, .release);
    notify(.normal);
}

test "process pressure source is shared and drained before restart" {
    if (!mac) return error.SkipZigTest;
    const callback = struct {
        fn f(_: Level) void {}
    }.f;
    try std.testing.expect((footprint() orelse 0) > 0);
    for (0..3) |_| {
        start(callback);
        start(callback);
        stop();
        try std.testing.expect(available());
        stop();
        try std.testing.expect(!available());
    }
}
