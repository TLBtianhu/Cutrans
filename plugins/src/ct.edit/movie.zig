//! QuickTime with one JPEG followed by a stereo PCM chunk per frame. Both
//! tracks use the sample clock so non-divisor frame rates do not drift.
const std = @import("std");
const ct = @import("cutrans");
const compose = @import("compose.zig");
const f = compose.f;
const Encoder = if (@import("builtin").os.tag == .macos) @import("platform/imageio.zig") else @import("jpeg.zig");
const alloc = std.heap.c_allocator;
const rate = 48000;
const limit = 512 * 1024 * 1024;
const Chunk = struct { offset: usize, jpeg: usize, samples: usize };

const Movie = struct {
    w: usize,
    h: usize,
    samples: usize,
    chunks: []Chunk,
    data: std.ArrayList(u8) = .empty,
    failed: bool = false,

    fn take(m: *Movie, n: usize) ?[]u8 {
        if (m.failed or n > limit - m.data.items.len) {
            m.failed = true;
            return null;
        }
        return m.data.addManyAsSlice(alloc, n) catch {
            m.failed = true;
            return null;
        };
    }
    pub fn bytes(m: *Movie, b: []const u8) void {
        @memcpy(m.take(b.len) orelse return, b);
    }
    fn zeros(m: *Movie, n: usize) void {
        @memset(m.take(n) orelse return, 0);
    }
    fn word(m: *Movie, x: usize) void {
        const p = m.take(4) orelse return;
        std.mem.writeInt(u32, p[0..4], @intCast(x), .big);
    }
    fn half(m: *Movie, x: usize) void {
        const p = m.take(2) orelse return;
        std.mem.writeInt(u16, p[0..2], @intCast(x), .big);
    }
    fn begin(m: *Movie, kind: *const [4]u8) usize {
        const pos = m.data.items.len;
        m.word(0);
        m.bytes(kind);
        return pos;
    }
    fn end(m: *Movie, pos: usize) void {
        if (!m.failed) std.mem.writeInt(u32, m.data.items[pos..][0..4], @intCast(m.data.items.len - pos), .big);
    }
    fn start(m: *Movie) usize {
        const ftyp = m.begin("ftyp");
        m.bytes("qt  ");
        m.word(0);
        m.bytes("qt  ");
        m.end(ftyp);
        return m.begin("mdat");
    }
    fn matrix(m: *Movie) void {
        for (0..9) |i| m.word(if (i == 8) 0x40000000 else if (i == 0 or i == 4) 65536 else 0);
    }
    fn add(m: *Movie, encoder: *Encoder, i: usize, rgba: []u8, pcm: []const f32) bool {
        // Flatten straight RGBA over black in the disposable frame buffer.
        for (std.mem.bytesAsSlice([4]u8, rgba)) |*p| {
            inline for (0..3) |k| p[k] = @intCast((@as(u16, p[k]) * p[3] + 127) / 255);
            p[3] = 255;
        }
        const offset = m.data.items.len;
        if (!encoder.encode(m, m.w, m.h, rgba) or m.failed) return false;
        m.chunks[i] = .{ .offset = offset, .jpeg = m.data.items.len - offset, .samples = pcm.len / 2 };
        const output = m.take(pcm.len * 2) orelse return false;
        for (pcm, 0..) |sample, j| {
            const x = if (std.math.isFinite(sample)) sample else 0;
            const v: i16 = if (x >= 1) 32767 else if (x <= -1) -32768 else roundSample(x * 32767);
            std.mem.writeInt(i16, output[2 * j ..][0..2], v, .little);
        }
        return true;
    }
    fn description(m: *Movie, audio: bool) void {
        const stsd = m.begin("stsd");
        defer m.end(stsd);
        m.word(0);
        m.word(1);
        const entry = m.begin(if (audio) "sowt" else "jpeg");
        defer m.end(entry);
        m.zeros(6);
        m.half(1);
        m.word(0);
        if (audio) {
            m.word(0);
            m.half(2);
            m.half(16);
            m.word(0);
            m.word(rate << 16);
        } else {
            m.bytes("appl");
            m.word(0);
            m.word(1024);
            m.half(m.w);
            m.half(m.h);
            m.word(72 << 16);
            m.word(72 << 16);
            m.word(0);
            m.half(1);
            m.bytes("\x04JPEG");
            m.zeros(27);
            m.half(24);
            m.half(0xffff);
        }
    }
    fn table(m: *Movie, audio: bool) void {
        const stbl = m.begin("stbl");
        defer m.end(stbl);
        m.description(audio);
        // Equal PCM chunk sizes are also equal picture durations.
        var runs: usize = 1;
        for (m.chunks[1..], 0..) |chunk, i| if (chunk.samples != m.chunks[i].samples) {
            runs += 1;
        };
        const stts = m.begin("stts");
        m.word(0);
        m.word(if (audio) 1 else runs);
        if (audio) {
            m.word(m.samples);
            m.word(1);
        } else {
            var i: usize = 0;
            while (i < m.chunks.len) {
                var j = i + 1;
                while (j < m.chunks.len and m.chunks[j].samples == m.chunks[i].samples) j += 1;
                m.word(j - i);
                m.word(m.chunks[i].samples);
                i = j;
            }
        }
        m.end(stts);
        const stsc = m.begin("stsc");
        m.word(0);
        m.word(if (audio) runs else 1);
        for (m.chunks, 0..) |chunk, i| {
            if (i != 0 and (!audio or chunk.samples == m.chunks[i - 1].samples)) continue;
            m.word(i + 1);
            m.word(if (audio) chunk.samples else 1);
            m.word(1);
        }
        m.end(stsc);
        const stsz = m.begin("stsz");
        m.word(0);
        m.word(if (audio) 4 else 0);
        m.word(if (audio) m.samples else m.chunks.len);
        if (!audio) for (m.chunks) |chunk| m.word(chunk.jpeg);
        m.end(stsz);
        const stco = m.begin("stco");
        m.word(0);
        m.word(m.chunks.len);
        for (m.chunks) |chunk| m.word(chunk.offset + if (audio) chunk.jpeg else 0);
        m.end(stco);
    }
    fn track(m: *Movie, audio: bool) void {
        const trak = m.begin("trak");
        defer m.end(trak);
        const tkhd = m.begin("tkhd");
        m.word(7);
        m.zeros(8);
        m.word(if (audio) 2 else 1);
        m.word(0);
        m.word(m.samples);
        m.zeros(12);
        m.half(if (audio) 256 else 0);
        m.half(0);
        m.matrix();
        m.word(if (audio) 0 else m.w << 16);
        m.word(if (audio) 0 else m.h << 16);
        m.end(tkhd);
        const mdia = m.begin("mdia");
        defer m.end(mdia);
        const mdhd = m.begin("mdhd");
        m.zeros(12);
        m.word(rate);
        m.word(m.samples);
        m.word(0);
        m.end(mdhd);
        const hdlr = m.begin("hdlr");
        m.word(0);
        m.bytes(if (audio) "mhlrsoun" else "mhlrvide");
        m.zeros(12);
        m.bytes(if (audio) "\x05Audio" else "\x05Video");
        m.end(hdlr);
        const minf = m.begin("minf");
        defer m.end(minf);
        const header = m.begin(if (audio) "smhd" else "vmhd");
        m.word(if (audio) 0 else 1);
        m.zeros(if (audio) 4 else 8);
        m.end(header);
        const dinf = m.begin("dinf");
        const dref = m.begin("dref");
        m.word(0);
        m.word(1);
        const url = m.begin("url ");
        m.word(1);
        m.end(url);
        m.end(dref);
        m.end(dinf);
        m.table(audio);
    }
    fn finish(m: *Movie, c: ct.Call, mdat: usize) ct.Value {
        m.end(mdat);
        const moov = m.begin("moov");
        const mvhd = m.begin("mvhd");
        m.zeros(12);
        m.word(rate);
        m.word(m.samples);
        m.word(65536);
        m.half(256);
        m.zeros(10);
        m.matrix();
        m.zeros(24);
        m.word(3);
        m.end(mvhd);
        m.track(false);
        m.track(true);
        m.end(moov);
        if (m.failed) return null;
        const out = c.buffer(m.data.items.len) orelse return null;
        @memcpy(out.bytes, m.data.items);
        return out.value;
    }
};

// IEEE nearest-even for the 16-bit signed PCM payload.
fn roundSample(x: f32) i16 {
    const low = @floor(x);
    const a: i16 = @intFromFloat(low);
    return if (x - low == 0.5 and a & 1 == 0) a else @intFromFloat(@floor(x + 0.5));
}

pub fn write(c: ct.Call, v: ct.Value, args: ct.Value) ct.Value {
    const w: usize = @intFromFloat(c.number(args, "width"));
    const h: usize = @intFromFloat(c.number(args, "height"));
    const fps: usize = @intFromFloat(c.number(args, "fps"));
    const count: usize = @intFromFloat(@round(c.number(v, "duration") * rate));
    if (count > std.math.maxInt(i32)) return c.fail("影片太长，请分段导出");
    const frames = (count * fps + rate - 1) / rate;
    if (!c.progress(0, "准备画面与双声道声音")) return c.fail("已取消");
    const bad = "无法初始化 MOV 编码";
    if (frames == 0 or count < frames or count * 4 + frames * 128 >= limit) return c.fail(bad);
    const rgba = alloc.alloc(u8, w * h * 4) catch return c.fail(bad);
    defer alloc.free(rgba);
    const pcm = alloc.alloc(f32, (rate / fps + 1) * 2) catch return c.fail(bad);
    defer alloc.free(pcm);
    var win: compose.Window = .{ .w = f(w), .h = f(h), .area = .{ .width = @intCast(w), .height = @intCast(h) }, .image = rgba, .pcm = pcm };
    const chunks = alloc.alloc(Chunk, frames) catch return c.fail(bad);
    defer alloc.free(chunks);
    var movie: Movie = .{ .w = w, .h = h, .samples = count, .chunks = chunks };
    defer movie.data.deinit(alloc);
    var encoder = Encoder.init() orelse return c.fail(bad);
    defer encoder.deinit();
    const mdat = movie.start();
    for (0..frames) |i| {
        var msg: [100]u8 = undefined;
        const label = std.fmt.bufPrintSentinel(&msg, "正在合成第 {d} / {d} 帧", .{ i + 1, frames }, 0) catch return c.fail(bad);
        if (!c.progress(0.97 * f(i) / f(frames), label.ptr)) return c.fail("已取消");
        const start = i * rate / fps;
        const stop = if (i + 1 == frames) count else (i + 1) * rate / fps;
        win.t = f(start) / rate;
        win.sound = .{ .first = @intCast(start), .frames = @intCast(stop - start), .rate = rate };
        @memset(rgba, 0);
        const samples = pcm[0 .. 2 * (stop - start)];
        @memset(samples, 0);
        if (win.compose(c, v)) |err| return c.fail(err);
        if (!movie.add(&encoder, i, rgba, samples)) return c.fail("MOV 编码失败或超过 512 MiB，请降低分辨率或缩短导出");
    }
    if (!c.progress(0.98, "正在封装 MOV")) return c.fail("已取消");
    const buffer = movie.finish(c, mdat) orelse return c.fail("MOV 封装失败");
    if (!c.progress(0.99, "暂存影片")) return c.fail("已取消");
    const title: ct.String = c.text(c.get(args, "title")) orelse "";
    const id = c.store(if (title[0] != 0) title else "多轨剪辑.mov", buffer);
    if (id == 0) return c.fail("暂存 MOV 失败");
    const out = c.clone(v) orelse return c.fail("无法保存导出结果");
    if (!c.putNumber(out, "movie", f(id))) return c.fail("无法保存导出结果");
    if (!c.progress(1, "导出完成，等待采纳")) return c.fail("已取消");
    return out;
}
