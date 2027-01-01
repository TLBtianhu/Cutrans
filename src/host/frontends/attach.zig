//! A stdio proxy and a shared endpoint for a desktop or windowless runtime.
//! The listener accepts connections and recycles a bounded number of slots.
//! Each connection processes its own stream in order. Dispatch and disconnect
//! can run concurrently across connections. A reply lives in its request arena.
const std = @import("std");
const c = std.c;
const transport = @import("transport.zig");
const S = []const u8;
const A = std.mem.Allocator;
const heap = std.heap.c_allocator;
const Address = c.sockaddr.un;
const Fd = c.fd_t;
const Disconnect = *const fn (*anyopaque, S) void;

fn close(sock: Fd) void {
    _ = c.close(sock);
}

fn configure(sock: Fd) !void {
    if (sock < 0 or c.fcntl(sock, c.F.SETFD, @as(c_int, c.FD_CLOEXEC)) < 0) return error.SocketFailed;
    if (c.fcntl(sock, c.F.SETFL, @as(c_int, @bitCast(c.O{ .NONBLOCK = true }))) < 0) return error.SocketFailed;
}

fn socket() !Fd {
    const sock = c.socket(c.AF.UNIX, c.SOCK.STREAM, 0);
    if (sock < 0) return error.SocketFailed;
    return sock;
}

fn wait(events: []c.pollfd, timeout: c_int) !void {
    while (true) {
        const n = c.poll(events.ptr, @intCast(events.len), timeout);
        if (n >= 0) return;
        if (c.errno(n) != .INTR) return error.SocketPollFailed;
    }
}

fn event(sock: Fd, mask: i16) c.pollfd {
    return .{ .fd = sock, .events = mask, .revents = 0 };
}

fn retry(n: isize) bool {
    return switch (c.errno(n)) {
        .INTR, .AGAIN => true,
        else => false,
    };
}

fn ownedMode(path: [*:0]const u8) !?u32 {
    if (@import("builtin").os.tag == .linux) {
        const linux = std.os.linux;
        var info: linux.Statx = undefined;
        switch (linux.errno(linux.statx(linux.AT.FDCWD, path, linux.AT.SYMLINK_NOFOLLOW, .BASIC_STATS, &info))) {
            .SUCCESS => {},
            .NOENT => return null,
            else => return error.SocketDirectory,
        }
        if (info.uid != c.geteuid()) return error.SocketDirectory;
        return info.mode;
    }
    var st: c.Stat = undefined;
    if (c.fstatat(c.AT.FDCWD, path, &st, c.AT.SYMLINK_NOFOLLOW) != 0)
        return if (c.errno(-1) == .NOENT) null else error.SocketDirectory;
    if (st.uid != c.geteuid()) return error.SocketDirectory;
    return st.mode;
}

// sockaddr_un is shorter than many custom home paths. Keep the socket in a
// private directory selected by the canonical home, never by the current cwd.
const Endpoint = struct {
    dir: [86]u8 = @splat(0),
    address: Address = .{ .path = @splat(0) },

    fn init(home: S, create: bool) !Endpoint {
        if (!std.fs.path.isAbsolute(home)) return error.ExpectedAbsolutePath;
        const home_z = try std.posix.toPosixPath(home);
        var resolved: [std.fs.max_path_bytes]u8 = undefined;
        const canonical = c.realpath(&home_z, &resolved) orelse return error.DesktopUnavailable;
        var digest: [32]u8 = undefined;
        std.crypto.hash.sha2.Sha256.hash(std.mem.span(canonical), &digest, .{});
        var ep: Endpoint = .{};
        const name = try std.fmt.bufPrintSentinel(&ep.dir, "/tmp/cutrans32-{d}-{s}", .{ c.geteuid(), std.fmt.bytesToHex(digest[0..16], .lower) }, 0);
        if (create and c.mkdir(name, 0o700) < 0 and c.errno(-1) != .EXIST) return error.SocketDirectory;
        const mode = try ownedMode(name) orelse return error.DesktopUnavailable;
        if (!c.S.ISDIR(mode) or mode & 0o077 != 0) return error.SocketDirectory;
        _ = try std.fmt.bufPrintSentinel(&ep.address.path, "{s}/runtime", .{name}, 0);
        return ep;
    }

    fn path(self: *const Endpoint) [*:0]const u8 {
        return @ptrCast(&self.address.path);
    }

    fn cleanup(self: *const Endpoint) void {
        _ = c.unlink(self.path());
        _ = c.rmdir(@ptrCast(&self.dir));
    }

    fn listen(self: *const Endpoint) !Fd {
        const sock = try socket();
        errdefer close(sock);
        try configure(sock);
        // The home lock excludes a live listener. Only remove a stale socket.
        if (try ownedMode(self.path())) |mode| {
            if (!c.S.ISSOCK(mode) or c.unlink(self.path()) < 0) return error.SocketPathOccupied;
        }
        if (c.bind(sock, @ptrCast(&self.address), @sizeOf(Address)) != 0) return error.SocketBindFailed;
        errdefer self.cleanup();
        if (c.chmod(self.path(), 0o600) != 0 or c.listen(sock, 32) != 0) return error.SocketListenFailed;
        return sock;
    }
};

// A connection selects its transport once. No packet sniffing or implicit
// fallback, including when the selected service is not installed.
pub const Mode = enum(u8) { run = 'R', mcp = 'M' };

/// Return a connected non-blocking stream. The caller owns the descriptor.
pub fn open(home: S, mode: Mode) !Fd {
    const ep = try Endpoint.init(home, false);
    const sock = try socket();
    errdefer close(sock);
    if (c.connect(sock, @ptrCast(&ep.address), @sizeOf(Address)) != 0) return switch (c.errno(-1)) {
        .NOENT, .CONNREFUSED => error.DesktopUnavailable,
        else => error.SocketConnectFailed,
    };
    if (!signal(sock, @backingInt(mode))) return error.DesktopDisconnected;
    try configure(sock);
    return sock;
}

/// Proxy stdin and stdout independently. Notifications have no response, and
/// queued requests may already be in flight when the caller closes stdin.
pub fn connect(home: S, mode: Mode) !void {
    const sock = try open(home, mode);
    defer close(sock);
    var input: [65536]u8 = undefined;
    var output: [65536]u8 = undefined;
    var pending: S = "";
    var eof = false;
    while (true) {
        var events = [_]c.pollfd{
            event(if (eof or pending.len > 0) -1 else 0, c.POLL.IN),
            event(sock, if (pending.len == 0) c.POLL.IN else c.POLL.IN | c.POLL.OUT),
        };
        try wait(&events, -1);
        if (events[0].revents != 0) {
            const n = c.read(0, &input, input.len);
            if (n < 0) {
                if (retry(n)) continue;
                return error.ReadFailed;
            }
            if (n == 0) {
                eof = true;
                _ = c.shutdown(sock, c.SHUT.WR);
            } else pending = input[0..@intCast(n)];
        }
        if (events[1].revents & c.POLL.OUT != 0 and pending.len != 0) {
            const n = c.send(sock, pending.ptr, pending.len, c.MSG.NOSIGNAL);
            if (n < 0) {
                if (!retry(n)) return error.DesktopDisconnected;
            } else pending = pending[@intCast(n)..];
        }
        if (events[1].revents & (c.POLL.IN | c.POLL.HUP | c.POLL.ERR) != 0) {
            const n = c.recv(sock, &output, output.len, 0);
            if (n < 0 and retry(n)) continue;
            if (n == 0 and eof) return;
            if (n <= 0) return error.DesktopDisconnected;
            var rest: S = output[0..@intCast(n)];
            while (rest.len > 0) {
                const sent = c.write(1, rest.ptr, rest.len);
                if (sent < 0 and c.errno(sent) == .INTR) continue;
                if (sent <= 0) return error.WriteFailed;
                rest = rest[@intCast(sent)..];
            }
        }
    }
}

const Peer = struct {
    sock: Fd,
    id: u64,
    mode: ?Mode = null,
    input: std.ArrayList(u8) = .empty,
    scanned: usize = 0,
    newline: ?usize = null,
    discarding: bool = false,
    output: std.Io.Writer.Allocating = .init(heap),
    sent: usize = 0,

    fn name(self: *const Peer, buf: *[32]u8) S {
        return std.fmt.bufPrint(buf, "{s}-{d}", .{ @tagName(self.mode.?), self.id }) catch unreachable;
    }

    fn deinit(self: *Peer) void {
        self.input.deinit(heap);
        self.output.deinit();
    }

    fn lost(ctx: *const anyopaque) bool {
        const peer: *const Peer = @ptrCast(@alignCast(ctx));
        // EOF on the read side is legitimate: a proxy can close stdin and
        // still need the complete reply. Check the write side without
        // consuming input or trying to write bytes to a live connection.
        var events = [_]c.pollfd{event(peer.sock, c.POLL.OUT)};
        wait(&events, 0) catch return true;
        return events[0].revents & (c.POLL.HUP | c.POLL.ERR | c.POLL.NVAL) != 0;
    }

    fn writing(self: *Peer) bool {
        return self.output.written().len > self.sent;
    }

    fn scan(self: *Peer) void {
        self.newline = std.mem.findScalarPos(u8, self.input.items, self.scanned, '\n');
        self.scanned = self.input.items.len;
    }

    // The slot is not reused until this thread returns. Only this thread
    // touches the buffers, including while the client's socket is blocked.
    fn serve(owner: *Desktop, slot: u8, sock: Fd, id: u64) void {
        var peer = Peer{ .sock = sock, .id = id };
        defer _ = signal(owner.fd(), slot);
        defer peer.deinit();
        defer if (peer.mode != null) {
            var buf: [32]u8 = undefined;
            owner.disconnect(owner.ctx, peer.name(&buf));
            owner.changed();
        };
        while (!owner.stopping.load(.acquire)) {
            // Keep the next line behind the previous reply. This also bounds
            // memory when the client sends a pipeline and never reads.
            if (peer.writing() or peer.newline == null) {
                var events = [_]c.pollfd{event(sock, if (peer.writing()) c.POLL.OUT else c.POLL.IN)};
                wait(&events, -1) catch return;
                if (owner.stopping.load(.acquire)) return;
            }
            peer.step(owner) catch return;
        }
    }

    fn step(self: *Peer, owner: *Desktop) !void {
        if (self.writing()) {
            const bytes = self.output.written()[self.sent..];
            const n = c.send(self.sock, bytes.ptr, bytes.len, c.MSG.NOSIGNAL);
            if (n < 0 and retry(n)) return;
            if (n <= 0) return error.Closed;
            self.sent += @intCast(n);
            if (!self.writing()) {
                self.output.deinit();
                self.output = .init(heap);
                self.sent = 0;
            }
            return;
        }
        if (self.newline == null) {
            var buf: [65536]u8 = undefined;
            const n = c.recv(self.sock, &buf, buf.len, 0);
            if (n < 0 and retry(n)) return;
            if (n < 0 or (n == 0 and self.input.items.len == 0 and !self.discarding)) return error.Closed;
            var bytes = buf[0..@intCast(n)];
            if (self.mode == null) {
                self.mode = std.enums.fromInt(Mode, bytes[0]) orelse return error.InvalidMode;
                bytes = bytes[1..];
            }
            try self.input.appendSlice(heap, bytes);
            if (n == 0) try self.input.append(heap, '\n');
            self.scan();
            if (self.newline == null and (self.discarding or self.input.items.len > transport.max_request)) {
                // As in stdio, drain one oversized line and recover on the
                // next request, without retaining its unbounded remainder.
                if (self.discarding) self.input.clearRetainingCapacity() else self.input.clearAndFree(heap);
                self.discarding = true;
                self.scanned = 0;
            }
        }
        if (self.newline) |end| {
            if (owner.stopping.load(.acquire)) return error.Closed;
            try owner.execute(self, self.input.items[0..end]);
            self.discarding = false;
            const remaining = self.input.items[end + 1 ..];
            std.mem.copyForwards(u8, self.input.items[0..remaining.len], remaining);
            self.input.shrinkRetainingCapacity(remaining.len);
            if (remaining.len == 0 and self.input.capacity > 65536) self.input.clearAndFree(heap);
            self.scanned = 0;
            self.scan();
        }
    }
};

fn signal(sock: Fd, byte: u8) bool {
    while (true) {
        const n = c.send(sock, @ptrCast(&byte), 1, c.MSG.NOSIGNAL);
        if (n < 0 and c.errno(n) == .INTR) continue;
        return n == 1;
    }
}

fn receive(sock: Fd, flags: c_int) ?u8 {
    var byte: u8 = 0;
    while (true) {
        const n = c.recv(sock, &byte, 1, flags);
        if (n < 0 and c.errno(n) == .INTR) continue;
        return if (n == 1) byte else null;
    }
}

pub const Desktop = struct {
    const limit = 32;
    const Connection = struct {
        sock: Fd,
        thread: std.Thread,

        fn finish(self: Connection) void {
            self.thread.join();
            close(self.sock);
        }
    };

    a: A,
    ctx: *anyopaque,
    dispatch: transport.Dispatch,
    disconnect: Disconnect,
    endpoint: Endpoint,
    lock: Fd,
    listener: Fd,
    channel: [2]Fd,
    thread: std.Thread = undefined,
    dirty: std.atomic.Value(bool) = .init(false),
    stopping: std.atomic.Value(bool) = .init(false),

    pub fn init(a: A, home: S, ctx: *anyopaque, dispatch: transport.Dispatch, disconnect: Disconnect) !*Desktop {
        if (!std.fs.path.isAbsolute(home)) return error.ExpectedAbsolutePath;
        var buf: [std.fs.max_path_bytes]u8 = undefined;
        const lock_path = try std.fmt.bufPrintSentinel(&buf, "{s}/.desktop.lock", .{home}, 0);
        const lock = c.open(lock_path, .{ .ACCMODE = .RDWR, .CREAT = true, .CLOEXEC = true, .NOFOLLOW = true }, @as(c_uint, 0o600));
        if (lock < 0) return error.DesktopLockFailed;
        errdefer close(lock);
        if (c.flock(lock, c.LOCK.EX | c.LOCK.NB) != 0) return error.DesktopAlreadyRunning;
        const endpoint = try Endpoint.init(home, true);
        const listener = try endpoint.listen();
        errdefer {
            close(listener);
            endpoint.cleanup();
        }
        var channel: [2]Fd = undefined;
        if (c.socketpair(c.AF.UNIX, c.SOCK.STREAM, 0, &channel) != 0) return error.SocketFailed;
        errdefer for (channel) |sock| close(sock);
        for (channel) |sock| if (c.fcntl(sock, c.F.SETFD, @as(c_int, c.FD_CLOEXEC)) < 0) return error.SocketFailed;
        const self = try a.create(Desktop);
        errdefer a.destroy(self);
        self.* = .{ .a = a, .ctx = ctx, .dispatch = dispatch, .disconnect = disconnect, .endpoint = endpoint, .lock = lock, .listener = listener, .channel = channel };
        self.thread = try std.Thread.spawn(.{}, run, .{self});
        return self;
    }

    /// The main thread may watch this descriptor to schedule a new frame.
    /// The desktop remains fully responsive to commands with no watcher.
    pub fn fd(self: *const Desktop) Fd {
        return self.channel[0];
    }

    pub fn poll(self: *Desktop) bool {
        if (receive(self.fd(), c.MSG.DONTWAIT) == null) return false;
        return self.dirty.swap(false, .acq_rel);
    }

    /// At most one unread byte, even if thousands of edits arrive while the
    /// main queue is suspended. There is never an acknowledgement to await.
    pub fn changed(self: *Desktop) void {
        if (!self.dirty.swap(true, .acq_rel)) _ = signal(self.channel[1], '!');
    }

    fn execute(self: *Desktop, peer: *Peer, line: S) !void {
        var name: [32]u8 = undefined;
        var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        defer arena.deinit();
        const server: transport.Server = .{
            .is_mcp = peer.mode.? == .mcp,
            .ctx = self.ctx,
            .dispatch = self.dispatch,
            .out = &peer.output.writer,
            .client = peer.name(&name),
            .connection = .{ .ctx = peer, .lost = Peer.lost },
        };
        defer self.changed();
        if (peer.discarding) return server.tooLarge();
        return server.request(arena.allocator(), line);
    }

    pub fn deinit(self: *Desktop) void {
        // Wake the listener. It wakes each socket and joins all workers
        // before any callback context or notification fd can disappear.
        self.stopping.store(true, .release);
        _ = c.shutdown(self.fd(), c.SHUT.RDWR);
        self.thread.join();
        for (self.channel) |sock| close(sock);
        close(self.listener);
        self.endpoint.cleanup();
        close(self.lock);
        self.a.destroy(self);
    }

    fn run(self: *Desktop) void {
        self.listen() catch |err| std.log.err("Runtime listener: {s}", .{@errorName(err)});
    }

    fn listen(self: *Desktop) !void {
        // channel[1] -> channel[0] carries coalesced GUI invalidations.
        // The reverse direction carries one byte per finished worker. It
        // never has more than 'limit' bytes outstanding, even during exit.
        var slots: [limit]?Connection = @splat(null);
        defer {
            self.stopping.store(true, .release);
            // The listener owns close(), so a descriptor cannot be reused
            // between shutdown and join. Wake blocked writers as well.
            for (slots) |slot| if (slot) |conn| {
                _ = c.shutdown(conn.sock, c.SHUT.RDWR);
            };
            for (slots) |slot| if (slot) |conn| conn.finish();
        }
        var serial: u64 = 0;
        while (!self.stopping.load(.acquire)) {
            const vacant: ?u8 = for (slots, 0..) |slot, i| {
                if (slot == null) break @intCast(i);
            } else null;
            // At capacity new clients wait in the kernel's accept queue.
            var events = [_]c.pollfd{
                event(self.channel[1], c.POLL.IN),
                event(if (vacant == null) -1 else self.listener, c.POLL.IN),
            };
            try wait(&events, -1);
            if (self.stopping.load(.acquire)) return;
            if (events[0].revents != 0) {
                const done = receive(self.channel[1], c.MSG.DONTWAIT) orelse return;
                slots[done].?.finish();
                slots[done] = null;
            }
            if (events[1].revents & c.POLL.IN != 0) {
                const sock = c.accept(self.listener, null, null);
                if (sock < 0) {
                    if (retry(sock) or c.errno(sock) == .CONNABORTED) continue;
                    return error.AcceptFailed;
                }
                configure(sock) catch {
                    close(sock);
                    continue;
                };
                serial += 1;
                // Nested plugin calls can use a larger stack. Only live
                // clients reserve one. Never lend workers a pointer to slots.
                const slot = vacant.?;
                const thread = std.Thread.spawn(.{ .stack_size = 16 * 1024 * 1024 }, Peer.serve, .{ self, slot, sock, serial }) catch |err| {
                    close(sock);
                    std.log.warn("Runtime worker: {s}", .{@errorName(err)});
                    continue;
                };
                slots[slot] = .{ .sock = sock, .thread = thread };
            }
        }
    }
};

// These socket tests exercise transport isolation with a synthetic service.
// Protocol interpretation is independently tested with the packaged MCP CTI.
fn adapterFixture(a: A, args: std.json.Value) !std.json.Value {
    const j = @import("../values.zig");
    const packet = try j.field(try j.field(args, "input"), "packet");
    const plan = if (j.get(packet, "params")) |params|
        try j.obj(a, .{ .op = try j.field(params, "name"), .args = try j.field(params, "arguments") })
    else
        try j.obj(a, .{ .reply = try j.obj(a, .{ .id = try j.field(packet, "id") }) });
    return j.obj(a, .{ .value = plan });
}

test "an idle and an interrupted client do not block the desktop or own another reader's gesture" {
    const t = std.testing;
    const scratch = std.mem.span(c.getenv("CUTRANS_SCRATCH_DIR") orelse return error.SkipZigTest);
    const Fixture = struct {
        thread: std.Thread.Id,
        calls: std.atomic.Value(usize) = .init(0),
        disconnected: std.atomic.Value(usize) = .init(0),

        fn dispatch(context: *anyopaque, a: A, op: S, args: std.json.Value, _: ?transport.Connection) !std.json.Value {
            if (std.mem.eql(u8, op, "service.call")) return adapterFixture(a, args);
            const self: *@This() = @ptrCast(@alignCast(context));
            std.debug.assert(self.thread != std.Thread.getCurrentId());
            _ = self.calls.fetchAdd(1, .release);
            return args;
        }
        fn disconnect(context: *anyopaque, _: S) void {
            const self: *@This() = @ptrCast(@alignCast(context));
            _ = self.disconnected.fetchAdd(1, .release);
        }
        fn open(ep: Endpoint) !Fd {
            const sock = try socket();
            errdefer close(sock);
            if (c.connect(sock, @ptrCast(&ep.address), @sizeOf(Address)) != 0) return error.ConnectionFailed;
            if (!signal(sock, @backingInt(Mode.mcp))) return error.TestSignal;
            return sock;
        }
        fn pump(server: *Desktop) !void {
            var events = [_]c.pollfd{event(server.fd(), c.POLL.IN)};
            try wait(&events, 2500);
            try t.expect(events[0].revents != 0);
            try t.expect(server.poll());
        }
    };
    var fixture: Fixture = .{ .thread = std.Thread.getCurrentId() };
    const home = try t.allocator.print("{s}/attach-{s}", .{ scratch, "longlonglonglonglonglonglonglonglonglonglonglonglonglonglonglonglonglonglonglong" });
    defer t.allocator.free(home);
    try std.Io.Dir.cwd().createDirPath(t.io, home);
    defer std.Io.Dir.cwd().deleteTree(t.io, home) catch unreachable;
    try t.expectError(error.DesktopUnavailable, connect(home, .mcp));
    {
        const server = try Desktop.init(t.allocator, home, &fixture, Fixture.dispatch, Fixture.disconnect);
        defer server.deinit();
        try t.expectError(error.DesktopAlreadyRunning, Desktop.init(t.allocator, home, &fixture, Fixture.dispatch, Fixture.disconnect));
        const ep = try Endpoint.init(home, false);
        const first = try Fixture.open(ep);
        defer close(first);
        try t.expectEqual(1, c.send(first, "{", 1, c.MSG.NOSIGNAL));
        const second = try Fixture.open(ep);
        defer close(second);
        const request =
            \\{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"state","arguments":{"_client":"fake"}}}
            \\{"jsonrpc":"2.0","id":2,"method":"ping"}
            \\
        ;
        try t.expectEqual(@as(isize, @intCast(request.len)), c.send(second, request.ptr, request.len, c.MSG.NOSIGNAL));
        // There is no UI event pump. Two replies must arrive without it.
        var received: [1024]u8 = undefined;
        var n: usize = 0;
        while (std.mem.countScalar(u8, received[0..n], '\n') != 2) {
            var events = [_]c.pollfd{event(second, c.POLL.IN)};
            try wait(&events, 2500);
            try t.expect(events[0].revents != 0);
            const len = c.recv(second, received[n..].ptr, received.len - n, c.MSG.DONTWAIT);
            try t.expect(len > 0);
            n += @intCast(len);
        }
        try t.expect(std.mem.find(u8, received[0..n], "mcp-2") != null);
        try t.expect(std.mem.find(u8, received[0..n], "fake") == null);
        try Fixture.pump(server);
        try t.expect(!server.poll());
        try t.expectEqual(1, fixture.calls.load(.acquire));
        _ = c.shutdown(second, c.SHUT.WR);
        try Fixture.pump(server);
        try t.expectEqual(1, fixture.disconnected.load(.acquire));
    }
    try t.expectEqual(2, fixture.disconnected.load(.acquire));
    try t.expectError(error.DesktopUnavailable, connect(home, .run));
}

test "a blocked dispatch leaves other connections free, including after slot reuse" {
    const t = std.testing;
    const scratch = std.mem.span(c.getenv("CUTRANS_SCRATCH_DIR") orelse return error.SkipZigTest);
    const Fixture = struct {
        latch: [2]Fd,
        calls: std.atomic.Value(usize) = .init(0),
        disconnected: std.atomic.Value(usize) = .init(0),

        fn dispatch(context: *anyopaque, a: A, op: S, args: std.json.Value, _: ?transport.Connection) !std.json.Value {
            if (std.mem.eql(u8, op, "service.call")) return adapterFixture(a, args);
            const self: *@This() = @ptrCast(@alignCast(context));
            _ = self.calls.fetchAdd(1, .release);
            if (std.mem.eql(u8, op, "observe")) {
                if (!signal(self.latch[1], 'S')) return error.TestSignal;
                try readable(self.latch[1], 5000);
                if (receive(self.latch[1], c.MSG.DONTWAIT) != 'G') return error.TestLatch;
            }
            return args;
        }
        fn disconnect(context: *anyopaque, _: S) void {
            const self: *@This() = @ptrCast(@alignCast(context));
            _ = self.disconnected.fetchAdd(1, .release);
        }
        fn open(ep: Endpoint) !Fd {
            const sock = try socket();
            errdefer close(sock);
            if (c.connect(sock, @ptrCast(&ep.address), @sizeOf(Address)) != 0) return error.ConnectionFailed;
            if (!signal(sock, @backingInt(Mode.mcp))) return error.TestSignal;
            return sock;
        }
        fn readable(fd_: Fd, timeout: c_int) !void {
            var events = [_]c.pollfd{event(fd_, c.POLL.IN)};
            try wait(&events, timeout);
            if (events[0].revents == 0) return error.TestTimeout;
        }
        fn reply(fd_: Fd, buf: []u8) !S {
            try readable(fd_, 2000);
            for (buf, 0..) |*byte, i| {
                byte.* = receive(fd_, c.MSG.DONTWAIT) orelse blk: {
                    try readable(fd_, 2000);
                    break :blk receive(fd_, c.MSG.DONTWAIT) orelse return error.TestTruncated;
                };
                if (byte.* == '\n') return buf[0..i];
            }
            return error.TestOversize;
        }
    };
    const late =
        \\{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"observe","arguments":{}}}
        \\
    ;
    const quick =
        \\{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"state","arguments":{}}}
        \\
    ;
    const home = try t.allocator.print("{s}/attach-bound", .{scratch});
    defer t.allocator.free(home);
    try std.Io.Dir.cwd().createDirPath(t.io, home);
    defer std.Io.Dir.cwd().deleteTree(t.io, home) catch unreachable;
    var fixture = Fixture{ .latch = undefined };
    if (c.socketpair(c.AF.UNIX, c.SOCK.STREAM, 0, &fixture.latch) != 0) return error.SocketFailed;
    defer for (fixture.latch) |sock| close(sock);
    var clients: [Desktop.limit + 1]Fd = @splat(-1);
    defer for (clients) |fd_| {
        if (fd_ >= 0) close(fd_);
    };
    {
        const server = try Desktop.init(t.allocator, home, &fixture, Fixture.dispatch, Fixture.disconnect);
        var owned = true;
        defer if (owned) server.deinit();
        const ep = try Endpoint.init(home, false);
        clients[0] = try Fixture.open(ep);
        const packed_lines = late ++ quick;
        try t.expectEqual(@as(isize, packed_lines.len), c.send(clients[0], packed_lines.ptr, packed_lines.len, c.MSG.NOSIGNAL));
        try Fixture.readable(fixture.latch[0], 2000);
        try t.expect(receive(fixture.latch[0], c.MSG.DONTWAIT) == 'S');
        // The first request is inside dispatch, not waiting on socket I/O.
        // Its next line must not run. Another client can still use the owner.
        var buf: [1024]u8 = undefined;
        clients[1] = try Fixture.open(ep);
        try t.expectEqual(@as(isize, quick.len), c.send(clients[1], quick.ptr, quick.len, c.MSG.NOSIGNAL));
        try t.expect(std.mem.find(u8, try Fixture.reply(clients[1], &buf), "mcp-2") != null);
        try t.expectEqual(2, fixture.calls.load(.acquire));
        // Fill all slots, then free one. The next socket must get a fresh
        // identity even when the name of the observer has not changed.
        for (clients[2..]) |*fd_| fd_.* = try Fixture.open(ep);
        const last = clients[Desktop.limit];
        try t.expectEqual(@as(isize, quick.len), c.send(last, quick.ptr, quick.len, c.MSG.NOSIGNAL));
        try t.expectError(error.TestTimeout, Fixture.readable(last, 40));
        close(clients[1]);
        clients[1] = -1;
        const fresh = try std.fmt.allocPrint(t.allocator, "mcp-{d}", .{Desktop.limit + 1});
        defer t.allocator.free(fresh);
        try t.expect(std.mem.find(u8, try Fixture.reply(last, &buf), fresh) != null);
        try t.expectEqual(3, fixture.calls.load(.acquire));
        try t.expect(signal(fixture.latch[0], 'G'));
        try t.expect(std.mem.find(u8, try Fixture.reply(clients[0], &buf), "\"id\":1") != null);
        try t.expect(std.mem.find(u8, try Fixture.reply(clients[0], &buf), "\"id\":2") != null);
        try t.expectEqual(4, fixture.calls.load(.acquire));
        try t.expect(server.poll());
        try t.expect(!server.poll());
        // Exit in the middle of a second dispatch. All sockets must wake
        // before join waits on this callback. The line behind it must not run.
        try t.expectEqual(@as(isize, packed_lines.len), c.send(clients[0], packed_lines.ptr, packed_lines.len, c.MSG.NOSIGNAL));
        try Fixture.readable(fixture.latch[0], 2000);
        try t.expect(receive(fixture.latch[0], c.MSG.DONTWAIT) == 'S');
        const shutdown = try std.Thread.spawn(.{}, Desktop.deinit, .{server});
        owned = false;
        defer shutdown.join();
        defer _ = signal(fixture.latch[0], 'G');
        try Fixture.readable(last, 2000);
        try t.expect(receive(last, c.MSG.DONTWAIT) == null);
    }
    try t.expectEqual(5, fixture.calls.load(.acquire));
    try t.expectEqual(clients.len, fixture.disconnected.load(.acquire));
}

test "an isolated operation cannot select a transport identity" {
    const t = std.testing;
    const Fixture = struct {
        fn dispatch(_: *anyopaque, _: A, _: S, args: std.json.Value, _: ?transport.Connection) !std.json.Value {
            return args;
        }
    };
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    var context: u8 = 0;
    var out: std.Io.Writer.Allocating = .init(arena.allocator());
    const server: transport.Server = .{ .is_mcp = false, .ctx = &context, .dispatch = Fixture.dispatch, .out = &out.writer };
    try server.request(arena.allocator(),
        \\{"op":"state","args":{"_client":"mcp-3","space":"s3"}}
    );
    try t.expectEqualStrings("{\"space\":\"s3\"}\n", out.written());
}

test "dropping the peer cancels a pending subscription but closing input still admits a reply" {
    var pair: [2]Fd = undefined;
    try std.testing.expect(c.socketpair(c.AF.UNIX, c.SOCK.STREAM, 0, &pair) == 0);
    defer close(pair[0]);
    var open_peer = true;
    defer if (open_peer) close(pair[1]);
    const reader = Peer{ .sock = pair[0], .id = 1 };
    try std.testing.expect(!Peer.lost(&reader));
    try std.testing.expect(c.shutdown(pair[1], c.SHUT.WR) == 0);
    try std.testing.expect(!Peer.lost(&reader));
    close(pair[1]);
    open_peer = false;
    try std.testing.expect(Peer.lost(&reader));
}
