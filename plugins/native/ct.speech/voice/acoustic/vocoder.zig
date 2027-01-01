//! V5's 48 kHz Generator. The original .pth contains the post-weight-norm
//! coefficients in F32, unlike the F16 S2 encoder and flow model.
const std = @import("std");
const ar = @import("../semantic/archive.zig");
const updates = @import("progress.zig");
const m = @import("math.zig");
const A = std.mem.Allocator;
const strides = [_]usize{ 10, 6, 2, 2, 2 };
const kernels = [_]usize{ 3, 7, 11 };
const Layer = struct {
    w: []const f32,
    b: []const f32,
    k: usize,

    fn read(a: A, archive: *const ar.Archive, id: usize, cin: usize, cout: usize, k: usize, transposed: bool) !Layer {
        const bias = archive.records[id];
        const kernel = archive.records[id + 1];
        if (bias.len != cout * 4 or kernel.len != cout * cin * k * 4) return error.BadSpeechTensor;
        const b: []const f32 = @alignCast(std.mem.bytesAsSlice(f32, bias));
        const w: []const f32 = @alignCast(std.mem.bytesAsSlice(f32, kernel));
        // Transposed convolution uses [input, output, kernel].
        return .{ .w = try m.packKernel(a, w, if (transposed) cout else cin, k), .b = try a.dupe(f32, b), .k = k };
    }
    fn conv(l: Layer, a: A, x: []const f32, out: []f32, dilation: usize) !void {
        return m.conv(a, x, l.w, l.b, out, l.k, dilation, 1);
    }
    fn upsample(l: Layer, a: A, x: []const f32, out: []f32) !void {
        const n = l.b.len;
        const cin = 2 * n;
        const stride = l.k / 2;
        const frames = x.len / cin;
        const ncols = l.k * n;
        const tile = @min(frames, 1024);
        const tmp = try a.alloc(f32, tile * ncols);
        defer a.free(tmp);
        std.debug.assert(out.len == frames * stride * n);
        @memset(out, 0);
        var start: usize = 0;
        while (start < frames) : (start += tile) {
            const rows = @min(tile, frames - start);
            m.gemm(rows, ncols, cin, x[start * cin ..], cin, l.w, ncols, false, tmp, ncols, 1, 0);
            for (0..rows) |j| {
                const pos = (start + j) * stride;
                const skip = stride / 2 -| pos;
                const at = (pos -| (stride / 2)) * n;
                const len = @min(ncols - skip * n, out.len - at);
                m.add(out[at..][0..len], tmp[j * ncols + skip * n ..][0..len]);
            }
        }
        m.addRows(out, l.b);
    }
};

const Residual = struct {
    dilated: [3]Layer,
    plain: [3]Layer,

    fn run(r: *const Residual, a: A, x: []const f32, y: []f32, tmp: []f32, hidden: []f32) !void {
        @memcpy(y, x);
        for ([_]usize{ 1, 3, 5 }, 0..) |d, i| {
            @memcpy(tmp, y);
            m.leaky(tmp, 0.1);
            try r.dilated[i].conv(a, tmp, hidden, d);
            m.leaky(hidden, 0.1);
            try r.plain[i].conv(a, hidden, tmp, 1);
            m.add(y, tmp);
        }
    }
};

pub const Vocoder = struct {
    arena: std.heap.ArenaAllocator,
    pre: Layer,
    post: Layer,
    ups: [5]Layer,
    residual: [15]Residual,

    pub fn init(allocator: A, job: *ar.Memory, weights: []const u8) !Vocoder {
        var file = try ar.Archive.open(job, weights, .vocoder);
        defer file.close();
        var arena = std.heap.ArenaAllocator.init(allocator);
        errdefer arena.deinit();
        const a = arena.allocator();
        var model: Vocoder = undefined;
        model.pre = try Layer.read(a, &file, 0, 100, 512, 7, false);
        for (strides, 0..) |stride, i| {
            const n = @as(usize, 256) >> @intCast(i);
            model.ups[i] = try Layer.read(a, &file, 2 + i * 2, 2 * n, n, stride * 2, true);
            for (kernels, 0..) |k, j| {
                const r = i * 3 + j;
                for (0..3) |v| {
                    const id = 12 + 12 * r + 2 * v;
                    model.residual[r].dilated[v] = try Layer.read(a, &file, id, n, n, k, false);
                    model.residual[r].plain[v] = try Layer.read(a, &file, id + 6, n, n, k, false);
                }
            }
        }
        model.post = try Layer.read(a, &file, 192, 16, 1, 7, false);
        model.arena = arena;
        return model;
    }
    pub fn deinit(self: *Vocoder) void {
        self.arena.deinit();
        self.* = undefined;
    }
    fn stage(self: *const Vocoder, a: A, i: usize, x: []f32) ![]f32 {
        const len = x.len / 2 * strides[i];
        const up = try a.alloc(f32, len);
        defer a.free(up);
        const hidden = try a.alloc(f32, len);
        defer a.free(hidden);
        const tmp = try a.alloc(f32, len);
        defer a.free(tmp);
        const partial = try a.alloc(f32, len);
        defer a.free(partial);
        const y = try a.alloc(f32, len);
        errdefer a.free(y);
        m.leaky(x, 0.1);
        try self.ups[i].upsample(a, x, up);
        for (0..3) |j| {
            try self.residual[i * 3 + j].run(a, up, if (j == 0) y else partial, tmp, hidden);
            if (j > 0) m.add(y, partial);
        }
        for (y) |*v| v.* /= 3;
        return y;
    }

    /// Input is normalized, time-major, 100 mel bands at 100 frames/s.
    /// Use a reclaiming scratch allocator, not a per-request arena.
    pub fn render(self: *const Vocoder, a: A, mel: []const f32, pcm: []f32) !void {
        return self.renderWithProgress(a, mel, pcm, null);
    }
    /// Every residual path reaches at most 60 positions on either side
    /// per stage. Tracing backwards through strides 2,2,2,6,10 and the
    /// pre/post convolutions needs at most 14 mel frames of context.
    /// Retain 16 frames at tile edges and emit only the center.
    pub fn renderWithProgress(self: *const Vocoder, a: A, mel: []const f32, pcm: []f32, progress: ?updates.Progress) !void {
        if (mel.len == 0 or mel.len % 100 != 0 or pcm.len != (mel.len / 100) * 480) return error.BadVoicePCM;
        const n = mel.len / 100;
        const tile = 384;
        const guard = 16;
        var start: usize = 0;
        while (start < n) : (start += tile) {
            try updates.report(progress, "还原 48 kHz 波形", start, n);
            const first = start -| guard;
            const end = @min(n, start + tile);
            const last = @min(n, end + guard);
            const frames = mel[first * 100 .. last * 100];
            if (first == 0 and last == n and end == n) {
                try self.renderTile(a, frames, pcm);
                break;
            }
            const tmp = try a.alloc(f32, (last - first) * 480);
            defer a.free(tmp);
            try self.renderTile(a, frames, tmp);
            @memcpy(pcm[start * 480 .. end * 480], tmp[(start - first) * 480 .. (end - first) * 480]);
        }
        try updates.report(progress, "还原 48 kHz 波形", n, n);
    }
    fn renderTile(self: *const Vocoder, a: A, mel: []const f32, pcm: []f32) !void {
        var x = try a.alloc(f32, mel.len / 100 * 512);
        defer a.free(x);
        {
            const logmel = try a.alloc(f32, mel.len);
            defer a.free(logmel);
            for (mel, logmel) |v, *dst| dst.* = (v + 1) * 7 - 12;
            try self.pre.conv(a, logmel, x, 1);
        }
        for (0..5) |i| {
            const y = try self.stage(a, i, x);
            a.free(x);
            x = y;
        }
        // torch.nn.functional.leaky_relu defaults to 0.01 here, not 0.1.
        m.leaky(x, 0.01);
        try self.post.conv(a, x, pcm, 1);
        m.tanh(pcm);
        for (pcm) |v| if (!std.math.isFinite(v)) return error.BadVoicePCM;
    }
};
