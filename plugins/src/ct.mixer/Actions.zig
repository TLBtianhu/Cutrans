const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const renderBlock = @import("plugin.zig").renderBlock;
const block_size = 16384;
const max_block_bytes = 8 * 1024 * 1024;
const max_u32 = std.math.maxInt(u32);

/// Float PCM, with a 64-bit ds64 chunk when RIFF's size fields overflow.
fn wav(buf: *[92]u8, rate: u32, frames: usize, channels: u16) []const u8 {
    const stride = channels * 4;
    const size = frames * stride;
    const rf64 = size + 56 - 8 > max_u32;
    const bytes = buf[0..if (rf64) @as(usize, 92) else 56];
    @memcpy(bytes[0..12], if (rf64) "RF64....WAVE" else "RIFF....WAVE");
    std.mem.writeInt(u32, bytes[4..8], if (rf64) max_u32 else @intCast(48 + size), .little);
    if (rf64) {
        @memcpy(bytes[12..20], "ds64\x1c\x00\x00\x00");
        std.mem.writeInt(u64, bytes[20..28], bytes.len - 8 + size, .little);
        std.mem.writeInt(u64, bytes[28..36], size, .little);
        std.mem.writeInt(u64, bytes[36..44], frames, .little);
        @memset(bytes[44..48], 0);
    }
    const fmt = bytes[bytes.len - 44 ..][0..44];
    @memcpy(fmt, "fmt ....\x03\x00............\x20\x00fact\x04\x00\x00\x00....data....");
    const words = [_]u32{ 16, rate, rate * stride, @intCast(@min(frames, max_u32)), if (rf64) max_u32 else @intCast(size) };
    for (words, [_]usize{ 4, 12, 16, 32, 40 }) |word, offset| std.mem.writeInt(u32, fmt[offset..][0..4], word, .little);
    std.mem.writeInt(u16, fmt[10..12], channels, .little);
    std.mem.writeInt(u16, fmt[20..22], stride, .little);
    return bytes;
}

fn trackTitle(allocator: std.mem.Allocator, i: usize, name: []const u8, file: bool) ![:0]u8 {
    // The numeric prefix distinguishes identically named tracks. Reserve room
    // for all five digits, the separator and extension, then stop before UTF-8
    // continuation bytes. Asset labels need no filesystem normalization.
    var end = if (file) @min(name.len, 255 - 5 - " · .wav".len) else name.len;
    while (end < name.len and name[end] & 0xc0 == 0x80) end -= 1;
    const title = try std.fmt.allocPrintSentinel(allocator, "{d:0>2} · {s}.wav", .{ i + 1, if (end == 0) @as([]const u8, "输入轨") else name[0..end] }, 0);
    if (file) for (title) |*ch| {
        if (ch.* < 32 or ch.* == 127 or ch.* == '/' or ch.* == '\\' or ch.* == ':') ch.* = '_';
    };
    return title;
}

fn stems(c: ct.Call, v: V, args: V) V {
    const rows = c.get(v, "tracks");
    const n = c.count(rows);
    if (n == 0) return c.fail("请先添加输入轨");
    const rate = c.number(args, "rate");
    const frames: usize = @intFromFloat(@round(rate * c.number(args, "duration")));
    const start: i64 = @intFromFloat(@round(rate * c.number(args, "start")));
    const channels: u16 = @intFromFloat(c.number(v, "channels"));
    const stride: usize = channels * 4;
    const bytes = frames * stride;
    const exporting = c.exporting();
    if (!exporting and bytes > 256 * 1024 * 1024 / n) return c.fail("分轨素材总量超过 256 MiB，请改用导出到目录");

    var arena = std.heap.ArenaAllocator.init(c.allocator());
    defer arena.deinit();
    const allocator = arena.allocator();
    const bad = "分轨列表分配失败";
    const titles = allocator.alloc([:0]u8, n) catch return c.fail(bad);
    const data = allocator.alloc([*]f32, n) catch return c.fail(bad);
    const files = if (exporting) null else allocator.alloc(V, n) catch return c.fail(bad);
    // All tracks share the same detector gains. Render them together, reducing
    // the window for wide layouts so that the packet never grows with duration.
    // Keep the product block * channels pointer-sized, even when @min can
    // represent the frame count alone in fewer than 16 bits.
    const block: usize = @min(frames, block_size, @max(1, max_block_bytes / (n * stride)));
    const buffer = if (exporting) allocator.alloc(f32, block * channels * n) catch return c.fail("分轨缓冲区分配失败") else null;
    var buf: [92]u8 = undefined;
    const header = wav(&buf, @intFromFloat(rate), frames, channels);
    for (0..n) |i| {
        if (c.cancelled()) return c.fail("已取消分轨");
        const name = c.slice(c.get(c.at(rows, i), "name")) orelse "";
        titles[i] = trackTitle(allocator, i, name, exporting) catch return c.fail("无法分配分轨名称");
        if (buffer) |pcm| {
            if (!c.outputWrite(titles[i], 0, header)) return null;
            data[i] = pcm.ptr + i * block * channels;
        } else {
            const output = c.buffer(header.len + bytes) orelse return c.fail("分轨缓冲区分配失败");
            if (@intFromPtr(output.bytes.ptr) % 4 != 0) return c.fail("分轨缓冲区未对齐");
            files.?[i] = output.value;
            @memcpy(output.bytes[0..header.len], header);
            data[i] = @ptrCast(@alignCast(output.bytes[header.len..].ptr));
        }
    }
    var latency: u32 = 0;
    var pos: usize = 0;
    while (pos < frames) : (pos += block) {
        if (!c.progress(@as(f64, @floatFromInt(pos)) / @as(f64, @floatFromInt(frames)), "正在混合分轨")) return c.fail("已取消分轨");
        const count: usize = @min(frames - pos, block);
        const window = ct.audio.Window{ .first = start + @as(i64, @intCast(pos)), .rate = @intFromFloat(rate), .frames = @intCast(count) };
        if (renderBlock(c, v, window, null, null, &latency, data, if (exporting) 0 else pos)) |why| return c.fail(why);
        if (exporting) {
            for (data, titles) |pcm, title| {
                if (!c.outputWrite(title, header.len + pos * stride, std.mem.sliceAsBytes(pcm[0 .. count * channels]))) return null;
            }
            if (!c.outputReset()) return null;
        }
    }
    if (exporting) return v;

    const list = c.array() orelse return c.fail(bad);
    const next = c.clone(v) orelse return c.fail(bad);
    for (files.?, titles) |file, title| {
        if (!c.progress(1, "正在写入分轨素材")) return c.fail("已取消分轨");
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
