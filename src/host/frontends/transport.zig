//! One JSON object per line on stdin/stdout. Dispatch borrows the request arena
//! for both input and response. Anything kept after dispatch must be copied.
const std = @import("std");
const jv = @import("../values.zig");
const A = std.mem.Allocator;
const V = std.json.Value;
const Str = []const u8;
const Writer = std.Io.Writer;
/// Borrowed only by the thread dispatching a request. This capability
/// never enters an operation's JSON arguments or an asynchronous producer.
pub const Connection = struct {
    ctx: *const anyopaque,
    lost: *const fn (*const anyopaque) bool,

    pub fn disconnected(self: Connection) bool {
        return self.lost(self.ctx);
    }
};
pub const Dispatch = *const fn (*anyopaque, A, Str, V, ?Connection) anyerror!V;
pub const max_request = 32 << 20;
const max_depth = 256; // std.json.Stringify's fixed stack
const empty = V{ .object = .empty };

fn same(a: Str, b: Str) bool {
    return std.mem.eql(u8, a, b);
}

pub fn timing(op: Str) bool {
    if (!same(op, "observe") and !same(op, "frame.get")) return false;
    return if (std.c.getenv("CUTRANS_MEDIA_TIMING")) |v| same(std.mem.span(v), "1") else false;
}

fn string(v: V, key: Str) Str {
    const field = v.object.get(key) orelse return "";
    return if (field == .string) field.string else "";
}

// The generated catalog also drives the SDK simulator and the reference
// manual. Never parse schema documents on the hot path for regular calls.
const protocol = @import("../protocol.zig");
const Catalog = struct {
    pub fn jsonStringify(_: Catalog, j: *std.json.Stringify) !void {
        try j.beginArray();
        for (protocol.tools_json) |row| try j.print("{s}", .{row});
        try j.endArray();
    }
};

fn known(op: Str) bool {
    for (protocol.tool_names) |name| if (same(name, op)) return true;
    return false;
}

fn emit(out: *Writer, value: anytype) !void {
    try std.json.Stringify.value(value, .{ .emit_null_optional_fields = false }, out);
    try out.writeByte('\n');
    try out.flush();
}

fn result(out: *Writer, id: V, value: anytype) !void {
    try emit(out, .{ .jsonrpc = "2.0", .id = id, .result = value });
}

fn fault(out: *Writer, id: V, code: i32, message: Str) !void {
    try emit(out, .{ .jsonrpc = "2.0", .id = id, .@"error" = .{ .code = code, .message = message } });
}

fn issue(a: A, key: Str, message: Str) !V {
    var body = empty;
    try body.object.put(a, "err", .{ .string = key });
    try body.object.put(a, "message", .{ .string = message });
    return body;
}

// Media blocks can contain tens of megabytes. Check an ASCII span at a
// time before emitting it verbatim. Anything else uses normal JSON escaping.
fn plain(bytes: Str) bool {
    const Vec = @Vector(16, u8);
    var p = bytes;
    while (p.len >= 16) : (p = p[16..]) {
        const v: Vec = p[0..16].*;
        if (@reduce(.Or, v < @as(Vec, @splat(32))) or @reduce(.Or, v > @as(Vec, @splat(126))) or
            @reduce(.Or, v == @as(Vec, @splat('"'))) or @reduce(.Or, v == @as(Vec, @splat('\\')))) return false;
    }
    for (p) |c| if (c < 32 or c > 126 or c == '"' or c == '\\') return false;
    return true;
}

const Encoded = struct {
    bytes: Str,
    pub fn jsonStringify(self: Encoded, j: *std.json.Stringify) !void {
        if (plain(self.bytes)) return j.print("\"{s}\"", .{self.bytes});
        try j.write(self.bytes);
    }
};

const Text = struct {
    value: Str,
    rgba: ?Str = null,
    pub fn jsonStringify(self: Text, j: *std.json.Stringify) !void {
        const rgba = self.rgba orelse return j.write(self.value);
        // Text is JSON inside a JSON string. Only the small metadata went
        // through both serializers. Replace its closing brace and quote.
        std.debug.assert(std.mem.endsWith(u8, self.value, "}\""));
        try j.print("{s}{s}\\\"rgba\\\":\\\"{s}\\\"}}\"", .{
            self.value[0 .. self.value.len - 2], if (self.value.len > 4) "," else "", rgba,
        });
    }
};

fn mediaPaths(media: ?V) ![]const V {
    const paths = try jv.list(media orelse return &.{});
    for (paths) |path| {
        const keys = try jv.list(path);
        if (keys.len > max_depth) return error.InvalidPath;
        for (keys) |key| _ = try jv.text(key);
    }
    return paths;
}

// Only the frontend knows which objects the command delivered. Never scan for
// "image" or "audio" inside arbitrary author data. A returned map can borrow
// long-lived state, so clone just the path we are about to modify.
fn mediaOwner(a: A, body: *V, path: V) !?*V {
    var owner = body;
    for (path.array.items) |key| {
        const child = owner.object.getPtr(key.string) orelse return null;
        if (child.* != .object) return null;
        child.* = try jv.copy(a, child.*);
        owner = child;
    }
    return owner;
}

fn toolResult(a: A, out: *Writer, id: V, reply: V, paths: []const V) !void {
    const Block = struct { type: Str, mimeType: ?Str = null, data: ?Encoded = null, text: ?Text = null, _meta: ?V = null };
    var blocks: std.ArrayList(Block) = .empty;
    var body = if (paths.len == 0) reply else try jv.copy(a, reply);
    var rgba: ?Str = null;
    for (paths) |path| {
        const owner = try mediaOwner(a, &body, path) orelse continue;
        for ([_]Str{ "image", "audio" }) |key| {
            const bytes = string(owner.*, key);
            if (bytes.len == 0) continue;
            try blocks.append(a, .{
                .type = key,
                .data = .{ .bytes = bytes },
                .mimeType = if (same(key, "image")) "image/png" else "audio/wav",
                ._meta = try jv.obj(a, .{ .@"cutrans.path" = path }),
            });
            _ = owner.object.orderedRemove(key);
        }
        if (path.array.items.len == 0) {
            if (owner.object.get("rgba")) |value| if (value == .string and plain(value.string)) {
                rgba = value.string;
                _ = owner.object.orderedRemove("rgba");
            };
        }
    }
    const metadata = try std.json.Stringify.valueAlloc(a, body, .{});
    try blocks.append(a, .{ .type = "text", .text = .{ .value = if (rgba != null) try std.json.Stringify.valueAlloc(a, metadata, .{}) else metadata, .rgba = rgba } });
    try result(out, id, .{ .content = blocks.items, .isError = string(reply, "err").len != 0 });
}

test "large media serialization round trips nested metadata, plain RGBA and escaped values" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    for ([_]Str{ "A", "ABCDEFGHIJKLMNOPQRSTUVWXYZ==", "abcdefghijklmno\\p", "abcdefghijklmnop\"\n图" }) |value| {
        for ([_]bool{ false, true }) |label| {
            var reply = empty;
            try reply.object.put(a, "image", .{ .string = value });
            try reply.object.put(a, "rgba", .{ .string = value });
            if (label) try reply.object.put(a, "name", .{ .string = "h\"\n图" });
            var buf = std.Io.Writer.Allocating.init(a);
            try toolResult(a, &buf.writer, .null, reply, try mediaPaths(try parse(a, "[[]]")));
            const message = try parse(a, buf.written());
            const blocks = message.object.get("result").?.object.get("content").?.array.items;
            try std.testing.expectEqualStrings(value, string(blocks[0], "data"));
            const body = try parse(a, string(blocks[1], "text"));
            try std.testing.expectEqualStrings(value, string(body, "rgba"));
            if (label) try std.testing.expectEqualStrings("h\"\n图", string(body, "name"));
        }
    }
}

pub const Server = struct {
    is_mcp: bool,
    ctx: *anyopaque,
    dispatch: Dispatch,
    out: *Writer,
    client: Str = "",
    connection: ?Connection = null,

    fn invalid(self: Server, a: A, reason: Str) !void {
        if (self.is_mcp) return self.route(a, .null, reason);
        try emit(self.out, .{ .err = "InvalidJSON", .message = reason });
    }

    pub fn tooLarge(self: Server) !void {
        var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        defer arena.deinit();
        try self.invalid(arena.allocator(), "Request too large");
    }

    pub fn request(self: Server, a: A, line: Str) !void {
        if (line.len > max_request) return self.tooLarge();
        if (std.mem.trim(u8, line, " \r\t").len == 0) return;
        const packet = parse(a, line) catch return self.invalid(a, "Parse error");
        if (self.is_mcp) return self.route(a, packet, null);

        // The management channel is also the installation bootstrap. It
        // neither needs nor implicitly selects a presentation service.
        if (packet != .object) return self.invalid(a, "每行请发送一个 JSON 对象。");
        const op = string(packet, "op");
        const args = packet.object.get("args") orelse empty;
        if (op.len == 0 or args != .object)
            return emit(self.out, .{ .err = "InvalidRequest", .message = "请提供 op 字符串和 args 对象。" });
        if (!known(op)) return emit(self.out, .{ .err = "UnknownOperation", .message = op });
        return emit(self.out, try self.invoke(a, op, args));
    }

    // Ask the installed adapter to interpret the envelope. Do not give it
    // the result of a command, or copy large media blocks through plugin
    // memory just to produce a response. Each packet permits at most one
    // actual command. An adapter cannot supply the caller's identity.
    fn route(self: Server, a: A, packet: V, problem: ?Str) !void {
        var input = try jv.obj(a, .{ .packet = packet, .nullValue = V.null });
        if (problem) |msg| try input.object.put(a, "error", jv.string(msg));
        const response = try self.invoke(a, "service.call", try jv.obj(a, .{ .service = jv.string("mcp"), .input = input }));
        const out = self.out;
        const id = if (jv.get(packet, "id")) |ident| switch (ident) {
            .string, .integer => ident,
            else => V.null,
        } else V.null;
        if (response.object.contains("err")) {
            const reason = string(response, "message");
            if (same(string(response, "err"), "MissingService"))
                return fault(out, id, -32000, try a.print("{s} · 请先在首页或用 run --isolated 安装并启用 MCP 服务，检查 CUTRANS_PROVIDERS 中 mcp 的选择。", .{reason}));
            return fault(out, id, -32000, if (reason.len != 0) reason else string(response, "err"));
        }
        const invalid_route = "Invalid MCP service response";
        const plan = response.object.get("value") orelse return fault(out, id, -32603, invalid_route);
        if (plan != .object) return fault(out, id, -32603, invalid_route);
        const map = plan.object;
        if (map.count() == 1) {
            if (map.get("reply")) |message| {
                if (message != .object) return fault(out, id, -32603, invalid_route);
                return emit(out, message);
            }
            if (map.get("silent")) |silent| {
                if (silent == .bool and silent.bool) return;
            }
            if (map.get("catalog")) |cat| {
                if (cat == .bool and cat.bool) return result(out, id, .{ .tools = Catalog{} });
            }
        }
        const op = string(plan, "op");
        const args = map.get("args") orelse return fault(out, id, -32603, invalid_route);
        const paths = mediaPaths(map.get("media")) catch return fault(out, id, -32603, invalid_route);
        const expected: usize = if (map.contains("media")) 3 else 2;
        if (op.len == 0 or args != .object or map.count() != expected)
            return fault(out, id, -32603, invalid_route);
        if (!known(op)) return fault(out, id, -32602, "Unknown tool");
        const value = try self.invoke(a, op, args);
        const timed = timing(op);
        const elapsed = @import("../evaluation/projection_cache.zig").clock;
        const start = if (timed) elapsed() else 0;
        try toolResult(a, out, id, value, paths);
        if (timed) std.debug.print("CT_WIRE {{\"wire_ns\":{d}}}\n", .{elapsed() -| start});
    }

    fn invoke(self: Server, a: A, op: Str, args: V) !V {
        // A pointer stream belongs to the transport connection. Never let
        // tool arguments choose the identity of an attached or local reader.
        var scoped = if (self.client.len != 0 or args.object.contains("_client")) try jv.copy(a, args) else args;
        if (self.client.len != 0) {
            try scoped.object.put(a, "_client", .{ .string = self.client });
        } else {
            _ = scoped.object.swapRemove("_client");
        }
        const response = self.dispatch(self.ctx, a, op, scoped, self.connection) catch |err|
            return issue(a, @errorName(err), try std.fmt.allocPrint(a, "{s} · {s}", .{ op, @errorName(err) }));
        if (response != .object) return issue(a, "InvalidResponse", "宿主应返回 JSON 对象。");
        if (!fitsWriter(response, max_depth)) return issue(a, "InvalidResponse", "宿主响应的 JSON 嵌套过深。");
        return response;
    }

    fn loop(self: Server, in: *std.Io.Reader, limit: usize) !void {
        while (true) {
            var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
            defer arena.deinit();
            var line: Writer.Allocating = .init(std.heap.page_allocator);
            defer line.deinit();
            _ = in.streamDelimiterLimit(&line.writer, '\n', .limited(limit + 1)) catch |err| switch (err) {
                error.StreamTooLong => {
                    _ = try in.discardDelimiterExclusive('\n');
                    try self.tooLarge();
                    if (in.bufferedLen() == 0) return;
                    in.toss(1);
                    continue;
                },
                else => return err,
            };
            const eof = in.bufferedLen() == 0;
            if (!eof) in.toss(1);
            const bytes = std.mem.trim(u8, line.written(), " \r\t");
            if (bytes.len > 0) try self.request(arena.allocator(), bytes);
            if (eof) return;
        }
    }
};

// Replies can contain data from disk or a plugin, independent of input depth.
// In MCP the body is serialized separately and sent as a text block.
fn fitsWriter(value: V, remaining: usize) bool {
    const children: []const V = switch (value) {
        .object => value.object.values(),
        .array => value.array.items,
        else => return true,
    };
    if (remaining == 0) return false;
    for (children) |child| if (!fitsWriter(child, remaining - 1)) return false;
    return true;
}

// Limit nesting before building the request tree.
fn parse(a: A, line: Str) !V {
    var scanner = std.json.Scanner.initCompleteInput(a, line);
    defer scanner.deinit();
    while (try scanner.next() != .end_of_document) {
        if (scanner.stackHeight() > max_depth) return error.TooDeep;
    }
    return std.json.parseFromSliceLeaky(V, a, line, .{});
}

pub fn serve(is_mcp: bool, ctx: *anyopaque, dispatch: Dispatch) !void {
    var threaded: std.Io.Threaded = .init_single_threaded;
    const io = threaded.io();
    var read_buf: [16384]u8 = undefined;
    var write_buf: [16384]u8 = undefined;
    var input = std.Io.File.stdin().readerStreaming(io, &read_buf);
    var output = std.Io.File.stdout().writerStreaming(io, &write_buf);
    const server = Server{ .is_mcp = is_mcp, .ctx = ctx, .dispatch = dispatch, .out = &output.interface };
    try server.loop(&input.interface, max_request);
}

const Mock = struct {
    calls: usize = 0,

    fn dispatch(context: *anyopaque, a: A, op: Str, args: V, _: ?Connection) !V {
        if (same(op, "service.call")) {
            // Synthetic plans keep this suite independent of every package.
            // tests/system/mcp37.py drives actual wire packets through a CTI.
            const input = try jv.field(args, "input");
            if (!same(try jv.str(args, "service"), "mcp") or try jv.field(input, "nullValue") != .null)
                return error.TestAdapterInput;
            if (jv.get(input, "error") != null) return error.TestBadFrame;
            return jv.obj(a, .{ .value = try jv.field(try jv.field(input, "packet"), "plan") });
        }
        const self: *Mock = @ptrCast(@alignCast(context));
        self.calls += 1;
        if (same(op, "write")) return error.Conflict;
        if (same(op, "delete")) return issue(a, "InUse", "仍有引用。");
        if (same(op, "discover")) {
            var nested = empty;
            for (0..max_depth) |_| {
                var wrap = empty;
                try wrap.object.put(a, "plugin", nested);
                nested = wrap;
            }
            return nested;
        }
        return args;
    }

    fn run(self: *Mock, a: A, mcp: bool, input: Str, limit: usize) ![]const V {
        var in = std.Io.Reader.fixed(input);
        var out: Writer.Allocating = .init(a);
        const server = Server{ .is_mcp = mcp, .ctx = self, .dispatch = dispatch, .out = &out.writer };
        try server.loop(&in, limit);
        var replies: std.ArrayList(V) = .empty;
        var lines = std.mem.tokenizeScalar(u8, out.written(), '\n');
        while (lines.next()) |line| try replies.append(a, try parse(a, line));
        return replies.items;
    }
};

test "routing plans emit replies, quiet notifications and a catalog without executing an operation" {
    var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer arena.deinit();
    var mock: Mock = .{};
    const replies = try mock.run(arena.allocator(), true,
        \\{"plan":{"reply":{"custom":"adapter"}}}
        \\{"plan":{"silent":true}}
        \\{"id":"list","plan":{"catalog":true}}
    , max_request);
    try std.testing.expectEqual(2, replies.len);
    try std.testing.expectEqualStrings("adapter", string(replies[0], "custom"));
    try std.testing.expectEqualStrings("list", string(replies[1], "id"));
    const rows = replies[1].object.get("result").?.object.get("tools").?.array.items;
    try std.testing.expectEqual(protocol.tool_names.len, rows.len);
    for (rows, protocol.tool_names) |row, name| {
        try std.testing.expectEqualStrings(name, string(row, "name"));
        const schema = row.object.get("inputSchema").?.object;
        const fields = schema.get("properties").?.object;
        const required = schema.get("required").?.array.items;
        try std.testing.expect(!schema.get("additionalProperties").?.bool);
        for (required) |field| try std.testing.expect(fields.contains(field.string));
    }
    try std.testing.expectEqual(0, mock.calls);
}

test "bad or ambiguous plans never execute, tool failures are recoverable and media uses blocks" {
    var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var mock: Mock = .{};
    const replies = try mock.run(a, true,
        \\{
        \\{"id":1,"plan":{"catalog":true,"op":"delete","args":{}}}
        \\{"id":2,"plan":{"op":"delete","args":[]}}
        \\{"id":3,"plan":{"op":"delete","args":{},"media":"bad"}}
        \\{"id":4,"plan":{"op":"unknown","args":{}}}
        \\{"id":5,"plan":{"op":"delete","args":{}}}
        \\{"id":6,"plan":{"op":"write","args":{}}}
        \\{"id":7,"plan":{"op":"observe","args":{"image":"AQ==","audio":"Ag==","label":"测试\n音画"},"media":[[]]}}
    , max_request);
    try std.testing.expectEqual(8, replies.len);
    const codes = [_]i64{ -32000, -32603, -32603, -32603, -32602 };
    for (codes, replies[0..codes.len]) |code, reply| {
        try std.testing.expectEqual(code, reply.object.get("error").?.object.get("code").?.integer);
    }
    for ([_]Str{ "InUse", "Conflict" }, replies[5..7]) |name, reply| {
        const res = reply.object.get("result").?.object;
        try std.testing.expect(res.get("isError").?.bool);
        const body = try parse(a, string(res.get("content").?.array.items[0], "text"));
        try std.testing.expectEqualStrings(name, string(body, "err"));
    }
    const res = replies[7].object.get("result").?.object;
    try std.testing.expect(!res.get("isError").?.bool);
    const blocks = res.get("content").?.array.items;
    try std.testing.expectEqual(3, blocks.len);
    try std.testing.expectEqualStrings("image/png", string(blocks[0], "mimeType"));
    try std.testing.expectEqualStrings("audio/wav", string(blocks[1], "mimeType"));
    const body = try parse(a, string(blocks[2], "text"));
    try std.testing.expectEqualStrings("测试\n音画", string(body, "label"));
    try std.testing.expectEqual(1, body.object.count());
    try std.testing.expectEqual(3, mock.calls);
}

test "run drains a long line, handles CRLF, skips empty lines and accepts EOF without LF" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    var mock: Mock = .{};
    const replies = try mock.run(arena.allocator(), false, " \r\n" ++ @as([1000]u8, @splat('x')) ++ "\n" ++
        \\{"op":"unknown"}
        \\{"op":"read","args":null}
        \\{"op":"read","args":{"id":1}}
    , 40);
    try std.testing.expectEqual(4, replies.len);
    try std.testing.expectEqualStrings("InvalidJSON", string(replies[0], "err"));
    try std.testing.expectEqualStrings("UnknownOperation", string(replies[1], "err"));
    try std.testing.expectEqualStrings("InvalidRequest", string(replies[2], "err"));
    try std.testing.expectEqual(1, replies[3].object.get("id").?.integer);
    try std.testing.expectEqual(1, mock.calls);
}

test "deep input or host output cannot overflow JSON serialization" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    try std.testing.expectError(error.TooDeep, parse(arena.allocator(), &@as([1000]u8, @splat('['))));
    var mock: Mock = .{};
    const replies = try mock.run(arena.allocator(), false,
        \\{"op":"discover"}
        \\{"op":"read","args":{"id":1}}
    , max_request);
    try std.testing.expectEqualStrings("InvalidResponse", string(replies[0], "err"));
    try std.testing.expectEqual(1, replies[1].object.get("id").?.integer);
}
