//! Per-block input and insert-chain sharing. Keep source views keyed by the
//! exact window. Select channels only after the whole insert chain.
const std = @import("std");
const ct = @import("cutrans");
const a = ct.audio;
const duck = @import("duck");
const V = ct.Value;
const S = ct.String;
const Inputs = @This();
const Source = struct { id: u64 = 0, member: S = "", audio: a.PCM = .{} };
const Chain = struct { source: Source = .{}, inserts: V = null };
pub const Input = struct { audio: a.PCM = .{}, envelope: ?[*]f32 = null };

c: ct.Call,
arena: std.mem.Allocator,
target: a.Window,
table: []Source,
chains: []Chain,

pub fn init(c: ct.Call, arena: std.mem.Allocator, w: a.Window, n: usize) !Inputs {
    var capacity: usize = 1;
    while (capacity < 2 * n) capacity *= 2;
    const table = try arena.alloc(Source, capacity);
    const chains = try arena.alloc(Chain, capacity);
    @memset(table, .{});
    @memset(chains, .{});
    return .{ .c = c, .arena = arena, .target = w, .table = table, .chains = chains };
}

const Ask = struct {
    id: u64,
    member: S,
    why: ?S = null,

    fn fail(ask: *Ask, message: S) ?a.PCM {
        ask.why = message;
        return null;
    }
    fn read(c: ct.Call, ask: *Ask, w: a.Window) ?a.PCM {
        const format = c.format(ask.id) orelse return ask.fail("不能取得输入格式");
        const single = ask.member[0] != 0;
        if (ct.equal(format, "ct.audio")) {
            if (single) return ask.fail("普通音频不能指定分轨");
            const query = w.request(c) orelse return ask.fail("不能创建采样请求");
            return a.read(c, c.read(ask.id, query), w) orelse ask.fail("输入音频格式、长度或时延无效");
        }
        if (!ct.equal(format, "ct.multitrack")) return ask.fail("需要音频或分轨投影");
        const keys = c.array() orelse return ask.fail("无法创建音轨选择");
        if (single) c.append(keys, c.str(ask.member) orelse return ask.fail("无法创建音轨键"));
        const value = a.multitrackRead(c, ask.id, w, keys) orelse return ask.fail("分轨与指定的音轨目录或采样请求不符");
        const tracks = c.get(value, "tracks");
        if (single) return a.read(c, c.at(tracks, 0), w) orelse ask.fail("所选分轨音频无效");
        if (c.number(value, "additive") == 0) return ask.fail("该来源的分轨不可直接相加，请选择一条音轨");
        const channels: u32 = if (c.count(tracks) == 0) 1 else @intFromFloat(c.number(c.at(tracks, 0), "channels"));
        const mixed = a.multitrackMix(c, value, w, channels);
        return a.read(c, mixed, w) orelse ask.fail("分轨声道布局或混音结果无效");
    }
};

fn recall(self: Inputs, id: u64, member: S, w: a.Window, out: *a.PCM) ?S {
    // Equal lengths can represent different amounts of history. Include
    // the offset to keep one read from overwriting an outstanding borrow.
    var key: [256]u8 = undefined;
    const name = std.fmt.bufPrintSentinel(&key, "in/{d}/{s}/{d}/{d}", .{ id, std.mem.span(member), w.frames, self.target.first - w.first }, 0) catch return "输入音轨键过长";
    var ask = Ask{ .id = id, .member = member };
    out.* = a.recall(self.c, name, w, &ask, Ask.read) orelse return ask.why orelse "无法保留输入音频";
    return null;
}

fn sourceHash(id: u64, member: S) u64 {
    var hash = id ^ (id >> 16);
    for (std.mem.span(member)) |ch| hash = hash *% 33 +% ch;
    return hash;
}

fn inputView(self: Inputs, id: u64, member: S, w: a.Window, out: *a.PCM) ?S {
    const hash = sourceHash(id, member) ^ @as(u64, @bitCast(w.first)) ^ w.frames;
    var index = hash & (self.table.len - 1);
    while (true) : (index = (index + 1) & (self.table.len - 1)) {
        const entry = &self.table[index];
        if (entry.id == 0) {
            if (self.recall(id, member, w, &entry.audio)) |why| return why;
            entry.id = id;
            entry.member = member;
        }
        if (entry.id == id and ct.equal(member, std.mem.span(entry.member)) and std.meta.eql(entry.audio.window, w)) {
            out.* = entry.audio;
            return null;
        }
    }
}

fn next(c: ct.Call, list: V, index: *usize) V {
    while (index.* < c.count(list)) {
        const slot = c.at(list, index.*);
        index.* += 1;
        if (c.number(slot, "bypass") == 0) return slot;
    }
    return null;
}

fn same(c: ct.Call, left: V, right: V) bool {
    var i: usize = 0;
    var j: usize = 0;
    while (true) {
        const x = next(c, left, &i);
        const y = next(c, right, &j);
        if (x == null or y == null) return x == null and y == null;
        if (c.number(x, "processor") != c.number(y, "processor") or c.number(x, "sidechain") != c.number(y, "sidechain")) return false;
    }
}

fn process(self: Inputs, id: u64, member: S, inserts: V, out: *a.PCM) ?S {
    const c = self.c;
    const w = self.target;
    var slots: [256]a.Slot = undefined;
    var sides: [256]u64 = undefined;
    var active: usize = 0;
    var i: usize = 0;
    var query: V = null;
    while (next(c, inserts, &i)) |insert| {
        if (query == null) query = w.request(c) orelse return "无法创建处理器采样请求";
        const resource = c.read(@intFromFloat(c.number(insert, "processor")), query);
        slots[active] = .{ .processor = a.handle(c, resource) orelse return "插槽未返回有效的 ct.processor 处理器" };
        sides[active] = @intFromFloat(c.number(insert, "sidechain"));
        active += 1;
    }
    const chain = slots[0..active];
    var stages: [256]a.Window = undefined;
    const extended = a.plan(chain, w, stages[0..active]) orelse return "处理器链的采样率、声道或扩展窗口不匹配";
    var src: a.PCM = undefined;
    if (self.inputView(id, member, extended, &src)) |why| return why;
    if (active == 0) {
        out.* = src;
        return null;
    }
    for (chain, 0..) |*slot, k| {
        const rule = slot.processor.?.sidechain;
        if (sides[k] != 0) {
            if (rule == a.side_none) return "此处理器不接收侧链";
            if (self.recall(sides[k], "", stages[k], &slot.sidechain)) |why| return why;
        } else if (rule == a.side_required) return "此处理器需要连接侧链";
    }
    const result = self.arena.alloc(f32, @as(usize, w.frames) * src.channels) catch return "处理器缓冲区分配失败";
    const latency = a.process(chain, w, src, result) orelse return "处理器链执行失败，请核对声道、侧链与时延";
    out.* = .{ .samples = result.ptr, .window = w, .channels = src.channels, .latency = latency };
    return null;
}

pub fn read(self: Inputs, row: V, result: *Input) ?S {
    const c = self.c;
    const w = self.target;
    const id: u64 = @intFromFloat(c.number(row, "source"));
    const member = c.text(c.get(row, "member")) orelse return "缺少来源音轨选择";
    const inserts = c.get(row, "inserts");
    var hash = sourceHash(id, member);
    var i: usize = 0;
    while (next(c, inserts, &i)) |slot| {
        hash = hash *% 33 +% @as(u64, @intFromFloat(c.number(slot, "processor")));
        hash = hash *% 33 +% @as(u64, @intFromFloat(c.number(slot, "sidechain")));
    }
    var index = hash & (self.chains.len - 1);
    while (true) : (index = (index + 1) & (self.chains.len - 1)) {
        const entry = &self.chains[index];
        const src = &entry.source;
        if (src.id == 0) {
            if (self.process(id, member, inserts, &result.audio)) |why| return why;
            src.* = .{ .id = id, .member = member, .audio = result.audio };
            entry.inserts = inserts;
            break;
        }
        if (id == src.id and ct.equal(member, std.mem.span(src.member)) and same(c, inserts, entry.inserts)) {
            result.audio = src.audio;
            break;
        }
    }
    if (c.number(row, "input") > @as(f64, @floatFromInt(result.audio.channels))) return "路由的输入声道超过源合成声道数";
    // The per-row detector comes after the shared chain.
    const side: u64 = @intFromFloat(c.number(row, "sidechain"));
    if (side != 0 and c.number(row, "depth") > 0) {
        const settings = duck.Settings{ .depth = c.number(row, "depth"), .threshold = c.number(row, "threshold"), .attack = c.number(row, "attack"), .release = c.number(row, "release") };
        var history: u32 = undefined;
        if (duck.ct_duck_history(settings, w.rate, &history) == 0) return "侧链包络所需的历史超出可取范围";
        const extended = w.expand(history, 0) orelse return "侧链包络所需的历史超出可取范围";
        var key: a.PCM = undefined;
        if (self.recall(side, "", extended, &key)) |why| return why;
        const envelope = self.arena.alloc(f32, w.frames) catch return "侧链包络计算失败";
        if (duck.ct_duck_envelope(settings, key, w, envelope.ptr) == 0) return "侧链包络计算失败";
        result.envelope = envelope.ptr;
        result.audio.latency = @max(result.audio.latency, key.latency);
    }
    return null;
}
