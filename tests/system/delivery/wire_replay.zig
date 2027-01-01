//! Test-only replica of the 83 toolResult path. Replay a captured image
//! reply or send the same preformatted bytes through the same 16 KiB writer.
const std = @import("std");
const A = std.mem.Allocator;
const V = std.json.Value;
const Str = []const u8;
const Writer = std.Io.Writer;
const empty = V{ .object = .empty };

fn same(a: Str, b: Str) bool {
    return std.mem.eql(u8, a, b);
}

fn string(v: V, key: Str) Str {
    const field = v.object.get(key) orelse return "";
    return if (field == .string) field.string else "";
}

fn emit(out: *Writer, value: anytype) !void {
    try std.json.Stringify.value(value, .{ .emit_null_optional_fields = false }, out);
    try out.writeByte('\n');
    try out.flush();
}

fn result(out: *Writer, id: V, value: anytype) !void {
    try emit(out, .{ .jsonrpc = "2.0", .id = id, .result = value });
}

fn toolResult(a: A, out: *Writer, id: V, reply: V, media: bool) !void {
    const Block = struct { type: Str, mimeType: ?Str = null, data: ?Str = null, text: ?Str = null };
    var blocks: [3]Block = undefined;
    var n: usize = 0;
    var body = reply;
    if (media) {
        body = empty;
        var fields = reply.object.iterator();
        while (fields.next()) |field| {
            const key = field.key_ptr.*;
            const value = field.value_ptr.*;
            if (value == .string and value.string.len > 0 and (same(key, "image") or same(key, "audio"))) {
                blocks[n] = .{ .type = key, .data = value.string, .mimeType = if (same(key, "image")) "image/png" else "audio/wav" };
                n += 1;
            } else try body.object.put(a, key, value);
        }
    }
    blocks[n] = .{ .type = "text", .text = try std.json.Stringify.valueAlloc(a, body, .{}) };
    try result(out, id, .{ .content = blocks[0 .. n + 1], .isError = string(reply, "err").len != 0 });
}

fn now() u64 {
    var t: std.c.timespec = undefined;
    if (std.c.clock_gettime(.MONOTONIC, &t) != 0) unreachable;
    return @as(u64, @intCast(t.sec)) * std.time.ns_per_s + @as(u64, @intCast(t.nsec));
}

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const wire = try std.Io.Dir.cwd().readFileAlloc(init.io, "response.json", a, .limited(32 << 20));
    const packet = try std.json.parseFromSliceLeaky(V, a, wire, .{});
    const id = packet.object.get("id").?;
    const items = packet.object.get("result").?.object.get("content").?.array.items;
    var reply = try std.json.parseFromSliceLeaky(V, a, string(items[1], "text"), .{});
    try reply.object.put(a, "image", items[0].object.get("data").?);
    var threaded: std.Io.Threaded = .init_single_threaded;
    const io = threaded.io();
    var read_buf: [16384]u8 = undefined;
    var write_buf: [16384]u8 = undefined;
    var input = std.Io.File.stdin().readerStreaming(io, &read_buf);
    var output = std.Io.File.stdout().writerStreaming(io, &write_buf);
    const out = &output.interface;
    std.debug.print("READY\n", .{});
    while (true) {
        const op = try input.interface.takeByte();
        var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        defer arena.deinit();
        const start = now();
        switch (op) {
            'S' => try toolResult(arena.allocator(), out, id, reply, true),
            'D' => {
                try out.writeAll(wire);
                try out.flush();
            },
            'Q' => return,
            else => return error.InvalidOperation,
        }
        const elapsed = now() - start;
        std.debug.print("{c} {d}\n", .{ op, elapsed });
    }
}
