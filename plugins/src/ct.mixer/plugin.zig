//! Mixing, metering and stem export share one sample-accurate renderer.
const std = @import("std");
const ct = @import("cutrans");
const a = ct.audio;
const V = ct.Value;
const S = ct.String;
const routing = @import("routing");
const Route = routing.Route;
const duck = @import("duck");
const automation = @import("automation");
const location = @import("location");
const Inputs = @import("Inputs.zig");
const Arena = std.heap.ArenaAllocator;
const Allocator = std.mem.Allocator;
extern fn ct_pan_weights(weights: [*]f64, point: [*]const f64, speakers: [*]const f64, channels: i32, stereo: i32) i32;

fn amp(db: f64) f64 {
    return @exp(db * 0.11512925464970229);
}
fn idx(n: i32) usize {
    return @intCast(n);
}
fn fp(n: anytype) f64 {
    return @floatFromInt(n);
}

export fn ct_locate(raw: *ct.CT, v: V) V {
    const c = ct.Call{ .raw = raw };
    const row = location.track(c, v) orelse return c.fail("找不到要定位的混音轨");
    const from = ct.MediaLocation.input(c) orelse return c.fail("音频位置无效");
    return location.position(c, c.number(from, "t"), null, c.get(row, "member"));
}

fn bus(c: ct.Call, groups: V, row: V, field: S) i32 {
    // Slot zero is the main bus. The remaining slots only live for this block.
    return @intCast(ct.abi.ct_index(c.raw, groups, c.get(row, field)) + 1);
}

fn route(c: ct.Call, arena: Allocator, groups: V, row: V, dest: S) ?Route {
    const list = c.get(row, "sends");
    const sends = arena.alloc(routing.Send, c.count(list)) catch return null;
    for (sends, 0..) |*s, j| {
        const e = c.at(list, j);
        s.* = .{ .dest = bus(c, groups, e, "group"), .pre = @intFromFloat(c.number(e, "pre")), .scale = amp(c.number(e, "db")) };
    }
    const result = Route{ .target = if (c.number(row, "sendOnly") != 0) -1 else bus(c, groups, row, dest), .ns = @intCast(sends.len), .send = if (sends.len == 0) null else sends.ptr };
    return if (routing.ct_route_valid(&result, @intCast(c.count(groups))) != 0) result else null;
}

const Plan = struct {
    routes: [257]Route = @splat(.{}),
    order: [256]i32 = undefined,
    side: [257]i32 = @splat(0),

    fn make(plan: *Plan, c: ct.Call, arena: Allocator, v: V) ?S {
        const groups = c.get(v, "groups");
        const channels = c.number(v, "channels");
        const speakers = c.count(c.get(v, "speakers"));
        if (speakers != 0 and fp(speakers) != channels) return "自定扬声器数量必须等于输出声道数";
        for ([_]bool{ false, true }) |group| {
            const rows = if (group) groups else c.get(v, "tracks");
            for (0..c.count(rows)) |i| {
                const row = c.at(rows, i);
                if (!group and c.number(row, "out") > channels) return "直达输出超过声道数";
                const keys = c.get(row, "keys");
                var k: usize = 1;
                while (k < c.count(keys)) : (k += 1) {
                    if (c.number(c.at(keys, k), "t") <= c.number(c.at(keys, k - 1), "t")) return "自动化关键帧的时间必须严格递增";
                }
                if (group) {
                    plan.side[i + 1] = bus(c, groups, row, "sidechain");
                    plan.routes[i + 1] = route(c, arena, groups, row, "parent") orelse return "无法建立编组路由";
                }
            }
        }
        if (routing.ct_route_order(&plan.routes, &plan.side, @intCast(c.count(groups)), &plan.order) == 0) return "编组、发送或侧链形成反馈环";
        return null;
    }
};

export fn ct_validate(raw: *ct.CT, v: V) V {
    const c = ct.Call{ .raw = raw };
    var arena = Arena.init(std.heap.c_allocator);
    defer arena.deinit();
    var plan: Plan = .{};
    return if (plan.make(c, arena.allocator(), v)) |why| c.str(why) else null;
}

const Meter = struct {
    tracks: ?[*]f64 = null,
    groups: ?[*]f64 = null,
    muted: []const u8 = &.{},
};
const Group = struct { cv: automation.Curve = .{}, mute: bool = false, gain: f64 = 0, peak: f64 = 0, threshold: f64 = 0, ratio: f64 = 0 };
const Track = struct {
    cv: automation.Curve = .{},
    path: Route = .{},
    input: Inputs.Input = .{},
    src: usize = 0,
    out: usize = 0,
    mute: bool = false,
    invert: bool = false,
    stereo: bool = false,
    fold: bool = false,
    gain: f64 = 0,
};

const Graph = struct {
    n: usize = 0,
    ng: usize = 0,
    stem: usize = 0,
    stereo: bool = false,
    master: f64 = 0,
    needed: [257]bool = @splat(false),
    plan: Plan = .{},
    groups: [257]Group = @splat(.{}),
    tracks: []Track = &.{},
    buses: []f64 = &.{},
    dry: ?[]f64 = null,
    speakers: [1024]automation.Position = undefined,

    fn feeds(g: *const Graph, r: Route) bool {
        if (r.target >= 0 and g.needed[idx(r.target)]) return true;
        for (r.sends()) |s| if (g.needed[idx(s.dest)]) return true;
        return false;
    }
    // Visit destinations before sources. A detector with no audible return
    // may still contribute to the gain of a selected group.
    fn select(g: *Graph, all_meters: bool) void {
        g.needed[g.stem] = true;
        var h = g.ng;
        while (h > 0) {
            h -= 1;
            const i = idx(g.plan.order[h]);
            const key = idx(g.plan.side[i]);
            if (!all_meters and g.groups[i].mute) {
                g.needed[i] = false;
                continue;
            }
            if (all_meters or g.feeds(g.plan.routes[i])) g.needed[i] = true;
            if (g.needed[i] and key != 0) g.needed[key] = true;
        }
    }

    fn prepare(g: *Graph, c: ct.Call, arena: Allocator, v: V, w: a.Window, latency: *u32, exporting: bool, meter: ?Meter) ?S {
        if (g.plan.make(c, arena, v)) |why| return why;
        const groups = c.get(v, "groups");
        const tracks = c.get(v, "tracks");
        const layout = c.get(v, "speakers");
        g.n = @intFromFloat(c.number(v, "channels"));
        g.stereo = g.n == 2 and c.count(layout) == 0;
        g.ng = c.count(groups);
        g.stem = idx(bus(c, groups, v, "stem"));
        g.master = amp(c.number(v, "masterDb"));
        const muted = (meter orelse Meter{}).muted;
        const count = c.count(tracks);
        if (muted.len != 0 and muted.len != count + g.ng) return "监听开关数与输入轨及编组数量不符";
        for (0..g.n) |j| g.speakers[j] = automation.speaker(c, layout, j, g.n);
        for (1..g.ng + 1) |i| {
            const row = c.at(groups, i - 1);
            const mute = c.number(row, "mute") != 0 or (muted.len != 0 and muted[count + i - 1] != 0);
            g.groups[i] = .{ .cv = automation.Curve.init(c, row), .mute = mute, .threshold = amp(c.number(row, "threshold")), .ratio = c.number(row, "ratio") };
        }
        const all_meters = meter != null and g.stem == 0;
        g.select(all_meters);
        g.buses = arena.alloc(f64, (g.ng + 1) * g.n) catch return "混音缓冲区分配失败";
        g.tracks = arena.alloc(Track, count) catch return "混音缓冲区分配失败";
        if (exporting) {
            const dry = arena.alloc(f64, g.tracks.len * g.n) catch return "混音缓冲区分配失败";
            @memset(dry, 0);
            g.dry = dry;
        }
        const inputs = Inputs.init(c, arena, w, g.tracks.len) catch return "输入表分配失败";
        var solo = false;
        for (0..g.tracks.len) |i| {
            if (c.number(c.at(tracks, i), "solo") != 0) solo = true;
        }
        for (g.tracks, 0..) |*r, i| {
            if (exporting and i % 64 == 0 and c.cancelled()) return "已取消分轨";
            const row = c.at(tracks, i);
            r.* = .{ .cv = automation.Curve.init(c, row), .path = route(c, arena, groups, row, "group") orelse return "无法建立轨道路由" };
            r.mute = c.number(row, "mute") != 0 or (solo and c.number(row, "solo") == 0) or
                (muted.len != 0 and muted[i] != 0) or (!all_meters and !g.feeds(r.path));
            if (r.mute) continue;
            if (inputs.read(row, &r.input)) |why| return why;
            latency.* = @max(latency.*, r.input.audio.latency);
            const input: usize = @intFromFloat(c.number(row, "input"));
            if (input == 0 and r.input.audio.channels > 2) return "多声道来源请明确选择输入声道，或用按序直通动作逐路接线";
            r.src = input -| 1;
            r.out = @intFromFloat(c.number(row, "out"));
            r.stereo = input == 0 and r.out == 0 and g.stereo and r.input.audio.channels == 2;
            r.fold = input == 0 and !r.stereo and r.input.audio.channels == 2;
            r.invert = c.number(row, "invert") != 0;
        }
        return null;
    }

    fn channel(g: *Graph, r: *Track, i: usize, ch: usize, pre: f64) void {
        routing.ct_route_add(&r.path, g.buses.ptr, @intCast(g.n), @intCast(ch), pre, r.gain * pre);
        if (g.dry) |dry| dry[i * g.n + ch] = pre;
    }

    fn mixTracks(g: *Graph, c: ct.Call, frame: usize, t: f64, meter: Meter) ?S {
        var weights: [1024]f64 = undefined;
        for (g.tracks, 0..) |*r, i| {
            if (r.mute) continue;
            const audio = r.input.audio;
            const src = audio.samples.? + frame * audio.channels;
            const envelope: f64 = if (r.input.envelope) |d| d[frame] else 1;
            const scale = if (r.invert) -envelope else envelope;
            const p = (if (r.fold) (0.5 * @as(f64, src[0]) + 0.5 * @as(f64, src[1])) else @as(f64, src[r.src])) * scale;
            if (p == 0 and !r.stereo and g.dry == null) continue;
            const k = r.cv.sample(c, t);
            r.gain = amp(k.db);
            var peak = @abs(p);
            if (r.stereo) {
                const left = p * (1 - @max(0, k.pos[0]));
                const right = src[1] * scale * (1 + @min(0, k.pos[0]));
                g.channel(r, i, 0, left);
                g.channel(r, i, 1, right);
                peak = @max(@abs(left), @abs(right));
            } else if (r.out != 0) {
                g.channel(r, i, r.out - 1, p);
            } else {
                if (ct_pan_weights(&weights, &k.pos, @ptrCast(&g.speakers), @intCast(g.n), @intFromBool(g.stereo)) == 0) return "声像权重无效";
                for (0..g.n) |j| g.channel(r, i, j, p * weights[j]);
            }
            if (meter.tracks) |peaks| peaks[i] = @max(peaks[i], peak * r.gain);
        }
        return null;
    }

    fn mixGroups(g: *Graph, c: ct.Call, t: f64, meter: Meter) void {
        for (g.plan.order[0..g.ng]) |index| {
            const i = idx(index);
            if (!g.needed[i]) continue;
            const group = &g.groups[i];
            const key = idx(g.plan.side[i]);
            group.gain = amp(group.cv.sample(c, t).db);
            if (key != 0) group.gain *= duck.ct_duck_gain(g.groups[key].peak, group.threshold, group.ratio);
            group.peak = 0;
            for (0..g.n) |j| {
                const pre = if (group.mute) 0 else g.buses[i * g.n + j];
                const post = pre * group.gain;
                g.buses[i * g.n + j] = post;
                group.peak = @max(group.peak, @abs(post));
                routing.ct_route_add(&g.plan.routes[i], g.buses.ptr, @intCast(g.n), @intCast(j), pre, post);
            }
            if (meter.groups) |peaks| peaks[i - 1] = @max(peaks[i - 1], group.peak);
        }
    }

    // Freeze the detector gains of the full mix. A reverse traversal then
    // yields each track's contribution, including pre- and post-fader sends.
    fn writeStems(g: *Graph, stems: []const [*]f32, frame: usize) bool {
        var weights: [257]f64 = @splat(0);
        if (g.stem == 0) weights[0] = g.master;
        var h = g.ng;
        while (h > 0) {
            h -= 1;
            const i = idx(g.plan.order[h]);
            const group = &g.groups[i];
            if (g.needed[i] and !group.mute)
                weights[i] = if (i == g.stem) group.gain else routing.ct_route_weight(&g.plan.routes[i], &weights, group.gain);
        }
        for (g.tracks, 0..) |*r, i| {
            const gain = if (r.mute) 0 else routing.ct_route_weight(&r.path, &weights, r.gain);
            for (0..g.n) |j| {
                const value: f32 = @floatCast(g.dry.?[i * g.n + j] * gain);
                if (!std.math.isFinite(value)) return false;
                stems[i][frame * g.n + j] = value;
            }
        }
        return true;
    }
};

pub fn renderBlock(c: ct.Call, v: V, w: a.Window, meter: ?Meter, out: ?[*]f32, latency: *u32, stems: ?[]const [*]f32, offset: usize) ?S {
    var arena = Arena.init(if (stems != null) c.allocator() else std.heap.c_allocator);
    defer arena.deinit();
    const allocator = arena.allocator();
    const g = allocator.create(Graph) catch return "路由表分配失败";
    g.* = .{};
    if (g.prepare(c, allocator, v, w, latency, stems != null, meter)) |why| return why;
    for (0..w.frames) |frame| {
        if (stems != null and frame % 256 == 0 and c.cancelled()) return "已取消分轨";
        @memset(g.buses, 0);
        const t = fp(w.first + @as(i64, @intCast(frame))) / fp(w.rate);
        if (g.mixTracks(c, frame, t, meter orelse .{})) |why| return why;
        g.mixGroups(c, t, meter orelse .{});
        for (0..g.n) |j| {
            const value: f32 = @floatCast(g.buses[g.stem * g.n + j] * (if (g.stem != 0) @as(f64, 1) else g.master));
            if (!std.math.isFinite(value)) return "混音超出浮点范围，请检查增益和输入";
            if (out) |pcm| pcm[frame * g.n + j] = value;
        }
        if (stems) |dest| if (!g.writeStems(dest, offset + frame)) return "分轨结果溢出";
    }
    return null;
}

fn mix(c: ct.Call, v: V, meter: ?Meter) V {
    const w = a.window(c, c.request()) orelse return c.fail("混音采样窗口无效");
    const n: u32 = @intFromFloat(c.number(v, "channels"));
    var latency: u32 = 0;
    const output = c.buffer(a.size(w.frames, n)) orelse return c.fail("混音输出分配失败");
    if (@intFromPtr(output.bytes.ptr) % 4 != 0) return c.fail("混音输出未对齐");
    if (renderBlock(c, v, w, meter, @ptrCast(@alignCast(output.bytes.ptr)), &latency, null, 0)) |why| return c.fail(why);
    return a.value(c, output.value, n, latency) orelse c.fail("无法创建音频结果");
}

export fn ct_render(raw: *ct.CT, v: V) V {
    return mix(.{ .raw = raw }, v, null);
}
export fn ct_mixer_measure(raw: *ct.CT, v: V, groups: i32, peaks: ?[*]f64, capacity: usize) V {
    return ct_mixer_monitor(raw, v, groups, peaks, capacity, null, 0);
}
export fn ct_mixer_monitor(raw: *ct.CT, v: V, groups: i32, peaks: ?[*]f64, capacity: usize, muted: ?[*]const u8, count: usize) V {
    const c = ct.Call{ .raw = raw };
    const n = c.count(c.get(v, if (groups != 0) "groups" else "tracks"));
    if ((groups != 0 and groups != 1) or (if (peaks != null) n > capacity else capacity != 0)) return c.fail("混音峰值表类型或容量无效");
    if (muted == null and count != 0) return c.fail("缺少监听开关");
    if (peaks) |p| @memset(p[0..n], 0);
    var meter: Meter = if (groups != 0) .{ .groups = peaks } else .{ .tracks = peaks };
    if (muted) |m| meter.muted = m[0..count];
    return mix(c, v, meter);
}
export fn ct_action(raw: *ct.CT, name: S, v: V, args: V) V {
    return @import("Actions.zig").apply(.{ .raw = raw }, name, v, args);
}
export fn ct_play(raw: *ct.CT, audio: V) V {
    return @import("Player.zig").play(.{ .raw = raw }, audio);
}
