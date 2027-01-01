//! Transport only. Keep the system curl loaded for the lifetime of the
//! process. Each fetch owns one easy handle, including its callback state.
//! No callback touches the session or the user interface.
const std = @import("std");
const builtin = @import("builtin");
const c = std.c;
const heap = std.heap.c_allocator;
const Cancel = std.atomic.Value(bool);
const Write = *const fn (*anyopaque, []const u8) anyerror!void;
const Easy = *anyopaque;

const Curl = struct {
    curl_global_init: *const fn (c_long) callconv(.c) c_int,
    curl_easy_init: *const fn () callconv(.c) ?Easy,
    curl_easy_cleanup: *const fn (Easy) callconv(.c) void,
    curl_easy_setopt: *const fn (Easy, c_int, ...) callconv(.c) c_int,
    curl_easy_perform: *const fn (Easy) callconv(.c) c_int,

    var mutex: c.pthread_mutex_t = .{};
    var shared: ?Curl = null;

    fn load() !Curl {
        _ = c.pthread_mutex_lock(&mutex);
        defer _ = c.pthread_mutex_unlock(&mutex);
        if (shared) |api| return api;
        const path = if (builtin.os.tag == .macos) "/usr/lib/libcurl.4.dylib" else "libcurl.so.4";
        const lib = c.dlopen(path, .{ .NOW = true }) orelse return error.HttpLibraryUnavailable;
        errdefer _ = c.dlclose(lib);
        var api: Curl = undefined;
        inline for (@typeInfo(Curl).@"struct".field_names) |field| {
            const ptr = c.dlsym(lib, field) orelse return error.HttpLibraryUnavailable;
            @field(api, field) = @ptrCast(@alignCast(ptr));
        }
        if (api.curl_global_init(3) != 0) return error.HttpLibraryUnavailable;
        shared = api;
        return api;
    }

    // The option number encodes the argument type in the public curl ABI.
    // In particular Darwin's variadic parameters must really be variadic.
    const Option = enum(c_int) {
        low_speed_limit = 19,
        low_speed_time = 20,
        no_progress = 43,
        follow_location = 52,
        max_redirects = 68,
        connect_timeout = 78,
        no_signal = 99,
        protocols = 181,
        redirect_protocols = 182,
        write_data = 10001,
        url = 10002,
        range = 10007,
        user_agent = 10018,
        header_data = 10029,
        progress_data = 10057,
        write_fn = 20011,
        header_fn = 20079,
        progress_fn = 20219,
    };

    fn set(api: Curl, easy: Easy, comptime opt: Option, value: anytype) !void {
        const arg = if (comptime @backingInt(opt) < 10000) @as(c_long, value) else value;
        if (api.curl_easy_setopt(easy, @backingInt(opt), arg) != 0) return error.HttpOptionFailed;
    }
};

const Receiver = struct {
    start: usize,
    cancelled: *const Cancel,
    sink: *anyopaque,
    write: Write,
    status: u16 = 0,
    wrong_range: bool = false,
    failure: ?anyerror = null,

    fn result(r: *Receiver) !void {
        if (r.cancelled.load(.acquire)) return error.Cancelled;
        if (r.failure) |e| return e;
        if (r.start != 0 and (r.status == 200 or r.status == 416 or r.wrong_range))
            return error.RangeUnavailable;
        if (r.status == 404) return error.HttpNotFound;
        if (r.status != (if (r.start == 0) @as(u16, 200) else 206)) return error.HttpResponse;
    }

    fn header(r: *Receiver, line: []const u8) void {
        // A redirect, proxy or interim reply can precede the final status.
        if (std.mem.startsWith(u8, line, "HTTP/")) {
            var words = std.mem.tokenizeAny(u8, line, " \t\r\n");
            _ = words.next();
            r.wrong_range = false;
            r.status = std.fmt.parseInt(u16, words.next() orelse "", 10) catch 0;
        } else if (std.ascii.startsWithIgnoreCase(line, "content-range:")) {
            var words = std.mem.tokenizeAny(u8, line["content-range:".len..], " \t\r\n-");
            r.wrong_range = true;
            if (!std.ascii.eqlIgnoreCase(words.next() orelse return, "bytes")) return;
            const first = std.fmt.parseInt(usize, words.next() orelse return, 10) catch return;
            if (first == r.start) r.wrong_range = false;
        }
    }

    fn headers(bytes: [*]const u8, size: usize, count: usize, r: *Receiver) callconv(.c) usize {
        const len = size * count;
        r.header(bytes[0..len]);
        return len;
    }

    fn body(bytes: [*]const u8, size: usize, count: usize, r: *Receiver) callconv(.c) usize {
        const len = size * count;
        // A redirect body cannot become part of a resumed object.
        if (r.status >= 300 and r.status < 400) return len;
        r.result() catch |err| {
            r.failure = err;
            return 0;
        };
        r.write(r.sink, bytes[0..len]) catch |err| {
            r.failure = err;
            return 0;
        };
        return len;
    }

    fn progress(r: *Receiver, _: i64, _: i64, _: i64, _: i64) callconv(.c) c_int {
        return @intFromBool(r.cancelled.load(.acquire));
    }
};

/// Feed only validated HTTP response bodies to the sink. On disconnect the
/// caller keeps the bytes already received and resumes at the new length.
pub fn fetch(url: []const u8, start: usize, cancelled: *const Cancel, sink: *anyopaque, write: Write) !void {
    if (cancelled.load(.acquire)) return error.Cancelled;
    if ((!std.ascii.startsWithIgnoreCase(url, "https://") and !std.ascii.startsWithIgnoreCase(url, "http://")) or
        std.mem.findScalar(u8, url, 0) != null) return error.InvalidHttpUrl;
    const api = try Curl.load();
    const address = try heap.dupeSentinel(u8, url, 0);
    defer heap.free(address);
    var receiver = Receiver{ .start = start, .cancelled = cancelled, .sink = sink, .write = write };
    const easy = api.curl_easy_init() orelse return error.HttpLibraryUnavailable;
    defer api.curl_easy_cleanup(easy);
    try api.set(easy, .protocols, 3); // HTTP and HTTPS
    try api.set(easy, .redirect_protocols, 3);
    try api.set(easy, .follow_location, 1);
    try api.set(easy, .max_redirects, 8);
    try api.set(easy, .no_signal, 1);
    try api.set(easy, .connect_timeout, 12);
    try api.set(easy, .low_speed_limit, 1);
    try api.set(easy, .low_speed_time, 30);
    try api.set(easy, .url, address.ptr);
    try api.set(easy, .user_agent, @as([*:0]const u8, "Cutrans"));
    try api.set(easy, .header_data, &receiver);
    try api.set(easy, .header_fn, &Receiver.headers);
    try api.set(easy, .write_data, &receiver);
    try api.set(easy, .write_fn, &Receiver.body);
    try api.set(easy, .progress_data, &receiver);
    try api.set(easy, .progress_fn, &Receiver.progress);
    try api.set(easy, .no_progress, 0);
    var range: [32]u8 = undefined;
    if (start > 0) {
        const request = try std.fmt.bufPrintSentinel(&range, "{d}-", .{start}, 0);
        try api.set(easy, .range, request.ptr);
    }
    const code = api.curl_easy_perform(easy);
    if (cancelled.load(.acquire)) return error.Cancelled;
    if (receiver.failure) |e| return e;
    if (code != 0) return error.HttpTransfer;
    try receiver.result();
}

test "only the expected response body reaches the package sink" {
    const Sink = struct {
        count: usize = 0,
        fn put(raw: *anyopaque, data: []const u8) !void {
            const s: *@This() = @ptrCast(@alignCast(raw));
            s.count += data.len;
        }
    };
    var s: Sink = .{};
    var cancel = Cancel.init(false);
    var r = Receiver{ .sink = &s, .start = 10, .write = Sink.put, .cancelled = &cancel };
    r.header("HTTP/2 302\r\n");
    try std.testing.expectEqual(3, Receiver.body("302", 1, 3, &r));
    try std.testing.expectEqual(0, s.count);
    r.header("HTTP/1.1 200 OK\r\n");
    try std.testing.expectEqual(0, Receiver.body("all", 1, 3, &r));
    try std.testing.expectError(error.RangeUnavailable, r.result());
    try std.testing.expectEqual(0, s.count);

    r.failure = null;
    r.header("HTTP/1.1 206 Partial Content\r\n");
    r.header("Content-Range: bytes 9-11/12\r\n");
    try std.testing.expectError(error.RangeUnavailable, r.result());
    r.header("HTTP/1.1 206 Partial Content\r\n");
    r.header("content-range: bytes 10-11/12\r\n");
    try std.testing.expectEqual(2, Receiver.body("ok", 1, 2, &r));
    try std.testing.expectEqual(2, s.count);
    cancel.store(true, .release);
    try std.testing.expectError(error.Cancelled, r.result());
}
