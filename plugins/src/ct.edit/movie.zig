//! QuickTime with one JPEG followed by a stereo PCM chunk per frame. Both
//! tracks use the sample clock so non-divisor frame rates do not drift.
const std = @import("std");
const ct = @import("cutrans");
const compose = @import("compose.zig");
const f = compose.f;
const Encoder = if (@import("builtin").os.tag == .macos) @import("platform/imageio.zig") else @import("jpeg.zig");
const Writer = @import("output");
const rate = 48000;
const asset_limit = 512 * 1024 * 1024;

const Movie = struct {
    w: usize,
    h: usize,
    samples: usize,
    fps: usize,
    // The only per-frame index retained during export. All offsets and both
    // tracks' timestamps can be reconstructed from these sizes and the clock.
    sizes: []u32,
    payload: usize = 0,
    large_offsets: bool = false,
    out: Writer,

    fn zeros(m: *Movie, n: usize) void {
        @memset(m.out.take(n) orelse return, 0);
    }
    fn word(m: *Movie, x: usize) void {
        m.out.int(u32, @intCast(x));
    }
    fn half(m: *Movie, x: usize) void {
        m.out.int(u16, @intCast(x));
    }
    fn begin(m: *Movie, kind: *const [4]u8) usize {
        const pos = m.out.pos();
        m.word(0);
        m.out.bytes(kind);
        return pos;
    }
    fn end(m: *Movie, pos: usize) void {
        if (!m.out.failed) m.out.patch(pos, u32, @intCast(m.out.pos() - pos));
    }
    fn start(m: *Movie) void {
        const ftyp = m.begin("ftyp");
        m.out.bytes("qt  ");
        m.word(0);
        m.out.bytes("qt  ");
        m.end(ftyp);
        // Reserve an eight-byte wide atom. For large media, replace both
        // headers with one extended-size mdat without moving the payload.
        m.word(8);
        m.out.bytes("wide");
        _ = m.begin("mdat");
        m.payload = m.out.pos();
    }
    fn span(m: *const Movie, i: usize) usize {
        const stop = if (i + 1 == m.sizes.len) m.samples else (i + 1) * rate / m.fps;
        return stop - i * rate / m.fps;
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
        const offset = m.out.pos();
        if (!encoder.encode(&m.out, m.w, m.h, rgba) or m.out.failed) return false;
        m.sizes[i] = @intCast(m.out.pos() - offset);
        const output = m.out.take(pcm.len * 2) orelse return false;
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
            m.out.bytes("appl");
            m.word(0);
            m.word(1024);
            m.half(m.w);
            m.half(m.h);
            m.word(72 << 16);
            m.word(72 << 16);
            m.word(0);
            m.half(1);
            m.out.bytes("\x04JPEG");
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
        for (1..m.sizes.len) |i| {
            if (i % 16384 == 0 and m.out.call.cancelled()) {
                m.out.reason = "已取消";
                m.out.failed = true;
                return;
            }
            if (m.span(i) != m.span(i - 1)) runs += 1;
        }
        const stts = m.begin("stts");
        m.word(0);
        m.word(if (audio) 1 else runs);
        if (audio) {
            m.word(m.samples);
            m.word(1);
        } else {
            var i: usize = 0;
            while (i < m.sizes.len and !m.out.failed) {
                const duration = m.span(i);
                var j = i + 1;
                while (j < m.sizes.len and m.span(j) == duration) j += 1;
                m.word(j - i);
                m.word(duration);
                i = j;
            }
        }
        m.end(stts);
        const stsc = m.begin("stsc");
        m.word(0);
        m.word(if (audio) runs else 1);
        for (0..if (audio) m.sizes.len else 1) |i| {
            if (m.out.failed) return;
            if (i != 0 and m.span(i) == m.span(i - 1)) continue;
            m.word(i + 1);
            m.word(if (audio) m.span(i) else 1);
            m.word(1);
        }
        m.end(stsc);
        const stsz = m.begin("stsz");
        m.word(0);
        m.word(if (audio) 4 else 0);
        m.word(if (audio) m.samples else m.sizes.len);
        if (!audio) for (m.sizes) |size| {
            if (m.out.failed) return;
            m.word(size);
        };
        m.end(stsz);
        const offsets = m.begin(if (m.large_offsets) "co64" else "stco");
        m.word(0);
        m.word(m.sizes.len);
        var at = m.payload;
        for (m.sizes, 0..) |size, i| {
            if (m.out.failed) return;
            const offset = if (audio) at + size else at;
            if (m.large_offsets) m.out.int(u64, offset) else m.word(offset);
            at += @as(usize, size) + 4 * m.span(i);
        }
        m.end(offsets);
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
        m.out.bytes(if (audio) "mhlrsoun" else "mhlrvide");
        m.zeros(12);
        m.out.bytes(if (audio) "\x05Audio" else "\x05Video");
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
    fn finish(m: *Movie) void {
        m.large_offsets = m.out.pos() > std.math.maxInt(u32);
        if (m.large_offsets) {
            const header = m.payload - 16;
            m.out.patch(header, u32, 1);
            m.out.patch(header + 4, u32, 0x6d646174); // mdat
            m.out.patch(header + 8, u64, m.out.pos() - header);
        } else {
            m.end(m.payload - 8);
        }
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
        if (m.out.failed) return;
        m.track(false);
        if (m.out.failed) return;
        m.track(true);
        m.end(moov);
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
    const frames = (count * fps + rate - 1) / rate;
    if (!c.progress(0, "准备画面与双声道声音")) return c.fail("已取消");
    const bad = "无法初始化 MOV 编码";
    if (frames == 0 or count < frames or count > std.math.maxInt(u32)) return c.fail(bad);
    if (!c.exporting() and count * 4 >= asset_limit) return c.fail("影片素材超过 512 MiB，请改用导出到目录");
    const alloc = c.allocator();
    const name = c.slice(c.get(args, "title")) orelse "";
    // Child handles and the strings borrowed through them expire at outputReset.
    const title = alloc.dupeSentinel(u8, if (name.len == 0) "多轨剪辑.mov" else name, 0) catch return c.fail(bad);
    defer alloc.free(title);
    const rgba = alloc.alloc(u8, w * h * 4) catch return c.fail(bad);
    defer alloc.free(rgba);
    const pcm = alloc.alloc(f32, (rate / fps + 1) * 2) catch return c.fail(bad);
    defer alloc.free(pcm);
    var win: compose.Window = .{ .w = f(w), .h = f(h), .area = .{ .width = @intCast(w), .height = @intCast(h) }, .image = rgba, .pcm = pcm };
    const sizes = alloc.alloc(u32, frames) catch return c.fail(bad);
    defer alloc.free(sizes);
    var movie: Movie = .{
        .w = w,
        .h = h,
        .samples = count,
        .fps = fps,
        .sizes = sizes,
        .out = .{ .call = c, .name = title, .asset_limit = asset_limit },
    };
    defer movie.out.deinit();
    var encoder = Encoder.init() orelse return c.fail(bad);
    defer encoder.deinit();
    movie.start();
    if (movie.out.failed) return c.fail(movie.out.reason);
    for (0..frames) |i| {
        var msg: [100]u8 = undefined;
        const label = std.fmt.bufPrintSentinel(&msg, "正在合成第 {d} / {d} 帧", .{ i + 1, frames }, 0) catch return c.fail(bad);
        if (!c.progress(0.97 * f(i) / f(frames), label.ptr)) return c.fail("已取消");
        const start = i * rate / fps;
        const stop = start + movie.span(i);
        win.t = f(start) / rate;
        win.sound = .{ .first = @intCast(start), .frames = @intCast(stop - start), .rate = rate };
        @memset(rgba, 0);
        const samples = pcm[0 .. 2 * (stop - start)];
        @memset(samples, 0);
        if (win.compose(c, v)) |err| return c.fail(err);
        if (!movie.add(&encoder, i, rgba, samples)) return c.fail(if (movie.out.failed) movie.out.reason else "MOV 编码失败");
        if (c.exporting()) {
            movie.out.flush();
            if (movie.out.failed) return c.fail(movie.out.reason);
            if (!c.outputReset()) return null;
        }
    }
    if (!c.progress(0.98, "正在封装 MOV")) return c.fail("已取消");
    movie.finish();
    if (movie.out.failed) return c.fail(movie.out.reason);
    if (!c.progress(1, if (c.exporting()) "正在交付影片" else "正在暂存影片素材")) return c.fail("已取消");
    return movie.out.finish(v, "movie");
}
