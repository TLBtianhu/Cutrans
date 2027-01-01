const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const renderBlock = @import("plugin.zig").renderBlock;
const header = 56;
const block_size = 16384;
const allocator = std.heap.c_allocator;

fn wav(bytes: []u8, rate: u32, frames: u32, channels: u16) void {
    const stride = channels * 4;
    const size = frames * stride;
    @memcpy(bytes[0..header], "RIFF....WAVEfmt ....\x03\x00............\x20\x00fact\x04\x00\x00\x00....data....");
    const words = [_]u32{ header - 8 + size, 16, rate, rate * stride, frames, size };
    for (words, [_]usize{ 4, 16, 24, 28, 44, 52 }) |word, offset| std.mem.writeInt(u32, bytes[offset..][0..4], word, .little);
    std.mem.writeInt(u16, bytes[22..24], channels, .little);
    std.mem.writeInt(u16, bytes[32..34], stride, .little);
}

fn stems(c: ct.Call, v: V, args: V) V {
    const rows = c.get(v, "tracks");
    const n = c.count(rows);
    if (n == 0) return c.fail("请先添加输入轨");
    const rate = c.number(args, "rate");
    const frames: u32 = @intFromFloat(@round(rate * c.number(args, "duration")));
    const start: i64 = @intFromFloat(@round(rate * c.number(args, "start")));
    const channels: u16 = @intFromFloat(c.number(v, "channels"));
    const bytes = ct.audio.size(frames, channels);
    if (bytes == 0 or bytes > 256 * 1024 * 1024 / n) return c.fail("分轨总量超过 256 MiB，请缩短窗口");
    const files = allocator.alloc(V, n) catch return c.fail("分轨列表分配失败");
    defer allocator.free(files);
    const data = allocator.alloc([*]f32, n) catch return c.fail("分轨列表分配失败");
    defer allocator.free(data);
    const list = c.array() orelse return c.fail("分轨列表分配失败");
    const next = c.clone(v) orelse return c.fail("分轨列表分配失败");
    for (0..n) |i| {
        const output = c.buffer(header + bytes) orelse return c.fail("分轨缓冲区分配失败");
        if (@intFromPtr(output.bytes.ptr) % 4 != 0) return c.fail("分轨缓冲区未对齐");
        files[i] = output.value;
        wav(output.bytes, @intFromFloat(rate), frames, channels);
        data[i] = @ptrCast(@alignCast(output.bytes[header..].ptr));
    }
    var latency: u32 = 0;
    var pos: u32 = 0;
    while (pos < frames) : (pos += block_size) {
        if (!c.progress(@as(f64, @floatFromInt(pos)) / @as(f64, @floatFromInt(frames)), "正在混合分轨")) return c.fail("已取消分轨");
        const window = ct.audio.Window{ .first = start + pos, .rate = @intFromFloat(rate), .frames = @min(frames - pos, block_size) };
        if (renderBlock(c, v, window, null, null, &latency, data, pos)) |why| return c.fail(why);
    }
    for (files, 0..) |file, i| {
        if (!c.progress(1, "正在写入分轨素材")) return c.fail("已取消分轨");
        const name = c.slice(c.get(c.at(rows, i), "name")) orelse @as([]const u8, "");
        const title = std.fmt.allocPrintSentinel(allocator, "{d:0>2} · {s}.wav", .{ i + 1, if (name.len != 0) name else @as([]const u8, "输入轨") }, 0) catch return c.fail("无法分配分轨名称");
        defer allocator.free(title);
        const label = c.str(title) orelse return c.fail("无法分配分轨名称");
        const id = c.store(title, file);
        if (id == 0) return c.fail("写入分轨素材失败");
        const item = c.object() orelse return c.fail("分轨条目分配失败");
        c.put(item, "name", label);
        if (!c.putNumber(item, "asset", @floatFromInt(id))) return null;
        c.append(list, item);
    }
    c.put(next, "stems", list);
    return next;
}

pub fn apply(c: ct.Call, name: ct.String, v: V, args: V) V {
    if (ct.equal(name, "stems")) return stems(c, v, args);
    if (!ct.equal(name, "patchbay")) return c.fail("未知动作");
    const count: usize = @intFromFloat(c.number(args, "count"));
    const from = c.number(args, "firstIn");
    const to = c.number(args, "firstOut");
    if (to + @as(f64, @floatFromInt(count)) - 1 > c.number(v, "channels")) return c.fail("请先增加输出声道数");
    if (from + @as(f64, @floatFromInt(count)) - 1 > 65536 or count + c.count(c.get(v, "tracks")) > 65536) return c.fail("超过输入声道或路由上限");
    const result = c.clone(v) orelse return c.fail("无法复制路由");
    const tracks = c.clone(c.get(v, "tracks")) orelse return c.fail("无法复制路由");
    c.put(result, "tracks", tracks);
    for (0..count) |i| {
        const row = c.object() orelse return c.fail("无法创建路由");
        for ([_]ct.String{ "source", "member", "group" }) |field| c.put(row, field, c.get(args, field));
        const offset: f64 = @floatFromInt(i);
        if (!c.putNumber(row, "input", from + offset) or !c.putNumber(row, "out", to + offset)) return null;
        c.append(tracks, row);
    }
    return result;
}
