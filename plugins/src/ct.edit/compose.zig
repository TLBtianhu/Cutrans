//! Picture time stays exact. Audio uses absolute frames to choose identical
//! interpolation neighbours for block splits, seeks and movie export.
const std = @import("std");
const ct = @import("cutrans");
const audio = ct.audio;
const Region = ct.Region;
const Signal = ct.Signal;
const Call = ct.Call;
const V = ct.Value;
const motion = @import("motion.zig");
const Motion = motion.Motion;
const clips_api = @import("clips");
const Clock = clips_api.Clock;
const Mapping = clips_api.Mapping;
const clipStop = clips_api.clipStop;
const source = clips_api.source;
pub const f = clips_api.f;

pub fn locate(c: Call, v: V) V {
    const q = c.request();
    const from = ct.MediaLocation.input(c) orelse return c.fail("媒体位置无效");
    const result = c.array() orelse return null;
    const bad = "请从指定轨道上的片段进入来源";
    var path: [*c]const u8 = c.text(c.get(q, "path")) orelse return c.fail(bad);
    const track = c.pathRow(v, &path, "tracks") orelse return c.fail(bad);
    const clip = c.pathRow(track, &path, "clips") orelse return c.fail(bad);
    if (!ct.equal(path, "/source")) return c.fail(bad);
    const id = c.get(clip, "$id");
    if (c.text(c.get(q, "branch"))) |branch| {
        if (!ct.equal(branch, c.slice(id) orelse return result)) return result;
    }
    const clips = c.get(track, "clips");
    const start = c.number(clip, "start");
    const t = c.number(from, "t");
    const index = if (start > 0 and c.number(clip, "in") > 0) c.index(clips, id) else null;
    const end = @min(c.number(v, "duration"), clipStop(c, clips, clip, index));
    const m = if (index) |i| Clock.at(c, clips, clip, i) else Mapping.init(c, clip);
    const reverse = c.number(q, "reverse") != 0;
    const anchor = if (c.get(c.get(q, "anchor"), "t")) |a| c.scalar(a) else null;
    const at = if (reverse) m.parent(t, start, end, anchor) orelse return result else t;
    if (at < start or at >= end) return result;
    const pos = ct.MediaLocation.at(c, if (reverse) at else m.within(at, start, end)) orelse return null;
    c.put(pos, "branch", id);
    if (c.get(from, "x") != null and !c.matches(from, "signal", "audio")) {
        const w = c.number(from, "width");
        const h = c.number(from, "height");
        if (w < 1 or h < 1 or w > std.math.maxInt(i32) or h > std.math.maxInt(i32)) return c.fail("定位画幅无效");
        const pose = Motion.init(c, clip, at - start, w, h);
        if (pose.alpha == 0 or c.number(track, "muted") != 0) return result;
        const x = c.number(from, "x");
        const y = c.number(from, "y");
        const p = if (reverse) pose.target(x, y) else pose.source(x, y);
        if (!(p.x >= 0 and p.x < w and p.y >= 0 and p.y < h)) return result;
        if (pose.coverage(if (reverse) p.x else x, if (reverse) p.y else y) <= 0.001) return result;
        if (!ct.MediaLocation.point(c, pos, p.x, p.y)) return null;
    }
    c.append(result, pos);
    return result;
}

fn edge(time: f64, w: audio.Window) u32 {
    // First sample whose actual timestamp is >= time. An epsilon here
    // included a sample before the in point and dropped one before the out.
    const rate = f(w.rate);
    const lower = @floor(time * rate);
    const frame = if (lower / rate < time) lower + 1 else lower;
    return @intFromFloat(@min(f(w.frames), @max(0, frame - f(w.first))));
}

// Recover an exact sample boundary after conversion to seconds. For example
// (60012 / 48000) * 48000 is slightly greater than 60012. Subtracting that
// error before a speed change shifts the interpolation phase. Preserve every
// fractional timestamp that is distinct from the integer frame's timestamp.
fn samplePosition(seconds: f64, rate: f64) f64 {
    const frames = seconds * rate;
    const nearest = @round(frames);
    return if (seconds == nearest / rate) nearest else frames;
}

pub const Window = struct {
    w: f64,
    h: f64,
    area: Region = .{ .width = 0, .height = 0 },
    t: f64 = 0,
    sound: audio.Window = .{},
    image: ?[]u8 = null,
    pcm: ?[]align(1) f32 = null,
    latency: u32 = 0,
    hidden: []const u8 = "",

    fn mix(win: *Window, src: audio.PCM, m: Mapping, first: u32, n: u32, gain: f64, fade: motion.Fade) bool {
        const samples = src.samples orelse return false;
        for (first..first + n) |i| {
            const frame = win.sound.first + @as(i64, @intCast(i));
            const pos = m.position(frame) - f(src.window.first);
            if (pos < 0 or pos > f(src.window.frames - 1)) return false;
            const a: usize = @intFromFloat(pos);
            const b = @min(a + 1, src.window.frames - 1);
            const level = gain * fade.level(f(frame));
            inline for (0..2) |k| {
                const ch: usize = if (src.channels == 1) 0 else k;
                const x: f64 = samples[a * src.channels + ch];
                const y: f64 = samples[b * src.channels + ch];
                const sample = @mulAdd(f64, pos - f(a), y - x, x) * level;
                const dst = &win.pcm.?[2 * i + k];
                dst.* += @floatCast(sample);
                if (!std.math.isFinite(dst.*)) return false;
            }
        }
        win.latency = @max(win.latency, src.latency);
        return true;
    }

    pub fn compose(win: *Window, c: Call, v: V) ?ct.String {
        win.latency = 0;
        const end = c.number(v, "duration");
        const tracks = c.get(v, "tracks");
        for (0..c.count(tracks)) |i| {
            const track = c.at(tracks, i);
            if (win.hidden.len > 0 and c.matches(track, "$id", win.hidden)) continue;
            if (c.number(track, "muted") != 0) continue;
            const clips = c.get(track, "clips");
            var clock: Clock = .{};
            for (0..c.count(clips)) |j| {
                if (win.clip(c, track, clips, j, end, &clock)) |err| return err;
            }
        }
        return null;
    }

    fn clip(win: *Window, c: Call, track: V, clips: V, index: usize, end: f64, clock: *Clock) ?ct.String {
        const p = c.at(clips, index);
        const seconds = clock.next(c, p);
        const id: u64 = @intFromFloat(c.number(p, "source"));
        if (id == 0) return null;
        const w = win.sound;
        const rate = f(w.rate);
        const start = c.number(p, "start");
        const clip_end = clipStop(c, clips, p, index);
        const until = @min(end, clip_end);
        const gain = c.number(track, "gain") * c.number(p, "gain");
        var picture = win.image != null and win.t >= start and win.t < until and c.number(p, "opacity") > 0;
        var first = if (win.pcm != null) edge(start, w) else 0;
        var last = if (win.pcm != null and gain > 0) edge(until, w) else 0;
        if (!picture and first >= last) return null;
        const kind = source(c, id) orelse return "无法识别片段来源格式";
        if (kind == .audio) picture = false;
        if (kind != .audio and kind != .av) last = 0;
        var pose: Motion = undefined;
        var area: Region = undefined;
        if (picture) {
            pose = Motion.init(c, p, win.t - start, win.w, win.h);
            if (pose.region(win.area)) |r| area = r else picture = false;
        }
        var m: Mapping = undefined;
        var fade: motion.Fade = undefined;
        if (first < last) {
            m = .{ .start = samplePosition(seconds.start, rate), .offset = samplePosition(seconds.offset, rate), .speed = seconds.speed };
            fade = .{ .start = samplePosition(start, rate), .end = samplePosition(clip_end, rate), .enter = c.number(p, "soundIn") * rate, .leave = c.number(p, "soundOut") * rate };
        }
        const picture_time = if (picture) seconds.within(win.t, start, until) else 0;
        while (picture or first < last) {
            var n = @min(last -| first, 4096);
            const begin = if (n > 0) @floor(m.position(w.first + first)) else 0;
            // A single AV request must start on the first interpolation neighbour.
            if (picture and n > 0 and @round(picture_time * rate) != begin) n = 0;
            const needed: u32 = if (n > 0) @intFromFloat(@ceil(m.position(w.first + first + n - 1)) - begin + 1) else 0;
            const block: audio.Window = .{ .first = @intFromFloat(begin), .frames = needed, .rate = w.rate };
            const req = (if (n > 0) block.request(c) else c.object()) orelse return "无法创建片段取样请求";
            if (picture) {
                if (!c.putNumber(req, "width", win.w) or !c.putNumber(req, "height", win.h) or !c.putNumber(req, "t", picture_time))
                    return "无法创建片段取样请求";
                if (f(area.width) != win.w or f(area.height) != win.h) c.put(req, "region", area.rect(c) orelse return "无法创建片段取样区域");
            }
            const signal: Signal = if (!picture) .audio else if (n > 0) .both else .image;
            if (kind == .av and !signal.select(c, req)) return "无法指定片段取样内容";
            const input = c.read(id, req) orelse return "片段取样失败";
            if (picture) {
                const rgba = Region.view(c, req, if (kind == .av) c.get(input, "image") else input) orelse return "片段图像与请求尺寸不符";
                pose.layer(win.image.?, rgba, win.area, area);
                picture = false;
            }
            if (n > 0) {
                const sound = if (kind == .av) c.get(input, "audio") else input;
                const src = audio.read(c, sound, block) orelse return "片段 PCM 长度、声道、时延或采样值错误";
                if (!win.mix(src, m, first, n, gain, fade)) return "片段插值位置越界或混合电平溢出";
            }
            first += n;
        }
        return null;
    }
};

pub fn render(c: Call, v: V, hidden: []const u8) V {
    const r = c.request();
    const signal = Signal.parse(c, r) orelse return c.fail("剪辑取样内容无效");
    var win: Window = .{ .w = c.number(r, "width"), .h = c.number(r, "height"), .t = c.number(r, "t"), .hidden = hidden };
    var image: V = null;
    var pcm: V = null;
    if (signal != .audio) {
        win.area = Region.parse(c, r) orelse return c.fail("剪辑画面区域无效");
        const buf = c.buffer(win.area.byteCount()) orelse return c.fail("无法分配剪辑画面");
        image = buf.value;
        win.image = buf.bytes;
    }
    if (signal != .image) {
        win.sound = audio.window(c, r) orelse return c.fail("剪辑声音取样窗口无效");
        const buf = c.buffer(audio.size(win.sound.frames, 2)) orelse return c.fail("无法分配剪辑声音");
        pcm = buf.value;
        win.pcm = std.mem.bytesAsSlice(f32, buf.bytes);
    }
    if (win.compose(c, v)) |err| return c.fail(err);
    const sound = if (pcm != null) audio.value(c, pcm, 2, win.latency) orelse return c.fail("无法生成剪辑声音") else null;
    return Signal.value(c, image, sound) orelse c.fail("无法生成音画投影");
}
