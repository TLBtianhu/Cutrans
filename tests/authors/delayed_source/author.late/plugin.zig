const ct = @import("cutrans");
const audio = ct.audio;

extern fn usleep(microseconds: u32) c_int;

const Init = struct { call: ct.Call, delay_steps: usize };
const period = 16384;

fn sample(i: usize) f32 {
    return if (i % 193 == 0) 1 else if (i % 293 == 0) -0.5 else 0;
}

const Pattern = struct {
    data: ?[]f32,

    pub fn init(m: *ct.Memory, args: Init) !Pattern {
        const a = m.allocator();
        const table = try a.alloc(f32, period);
        errdefer a.free(table);
        for (0..args.delay_steps) |_| {
            if (args.call.cancelled()) return error.Cancelled;
            _ = usleep(5000);
        }
        if (args.call.cancelled()) return error.Cancelled;
        for (table, 0..) |*x, i| x.* = sample(i);
        return .{ .data = table };
    }

    pub fn shrink(self: *Pattern, m: *ct.Memory) void {
        if (self.data) |data| m.allocator().free(data);
        self.data = null;
    }

    pub fn deinit(self: *Pattern, m: *ct.Memory) void {
        self.shrink(m);
    }
};

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const w = audio.window(c, c.request()) orelse return c.fail("采样范围无效");
    const level: f32 = @floatCast(c.number(values, "amplitude"));
    // 只让首次构造的耗时随首帧而变。每个位置和观察者共用同一张表。
    var status: ct.InstanceStatus = undefined;
    const pool = ct.Pool(Pattern, Init).borrow(c, .{
        .kind = "markers/1",
        .key = "",
        .status = &status,
    }, .{
        .call = c,
        .delay_steps = if (w.first < 0) 240 else if (w.first == 0) 60 else 10,
    });
    defer if (pool) |p| p.release();
    if (c.cancelled() or status == .cancelled) return null;
    if (pool == null and status != .budget) return c.fail("校验表构造失败");
    const table = if (pool) |p| p.item.data else null;
    const pcm = c.buffer(audio.size(w.frames, 2)) orelse return c.fail("无法分配校验音频");
    const dst: [*]f32 = @ptrCast(@alignCast(pcm.bytes.ptr));
    var offset: usize = @intCast(@mod(w.first, period));
    for (0..w.frames) |i| {
        if (i % 4096 == 0 and c.cancelled()) return null;
        const x = if (table) |data| data[offset] else sample(offset);
        dst[2 * i] = if (level == 0) 0 else x * level;
        dst[2 * i + 1] = if (level == 0) 0 else x * level * 0.5;
        offset = (offset + 1) % period;
    }
    return audio.value(c, pcm.value, 2, 0) orelse c.fail("无法交付校验音频");
}
