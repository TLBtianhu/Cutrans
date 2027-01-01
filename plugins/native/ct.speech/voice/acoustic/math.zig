// Time-major [frames, channels] throughout. PyTorch stores linear weights
// [output, input]. The native BLAS call consumes them directly.
const std = @import("std");
const A = std.mem.Allocator;

extern fn cblas_sgemm(order: c_int, ta: c_int, tb: c_int, m: c_int, n: c_int, k: c_int, alpha: f32, lhs: [*]const f32, lda: c_int, rhs: [*]const f32, ldb: c_int, beta: f32, y: [*]f32, ldc: c_int) void;
extern fn vvexpf(out: [*]f32, x: [*]const f32, n: *const c_int) void;
extern fn vvtanhf(out: [*]f32, x: [*]const f32, n: *const c_int) void;
extern fn erff(x: f32) f32;
extern fn vDSP_maxv(x: [*]const f32, stride: isize, out: *f32, n: usize) void;
extern fn vDSP_sve(x: [*]const f32, stride: isize, out: *f32, n: usize) void;

pub inline fn fl(n: usize) f32 {
    return @floatFromInt(n);
}
inline fn ci(n: usize) c_int {
    return @intCast(n);
}
pub fn gemm(m: usize, n: usize, k: usize, lhs: []const f32, lda: usize, rhs: []const f32, ldb: usize, transposed: bool, out: []f32, ldc: usize, scale: f32, beta: f32) void {
    std.debug.assert(m != 0 and n != 0 and k != 0);
    std.debug.assert(lhs.len >= (m - 1) * lda + k and out.len >= (m - 1) * ldc + n);
    std.debug.assert(rhs.len >= if (transposed) (n - 1) * ldb + k else (k - 1) * ldb + n);
    cblas_sgemm(101, 111, if (transposed) 112 else 111, ci(m), ci(n), ci(k), scale, lhs.ptr, ci(lda), rhs.ptr, ci(ldb), beta, out.ptr, ci(ldc));
}
pub fn add(x: []f32, y: []const f32) void {
    for (x, y) |*dst, src| dst.* += src;
}
pub fn addRows(x: []f32, bias: []const f32) void {
    var i: usize = 0;
    while (i < x.len) : (i += bias.len) add(x[i..][0..bias.len], bias);
}
pub fn dense(x: []const f32, weight: []const f32, bias: []const f32, out: []f32) void {
    const n = bias.len;
    const k = weight.len / n;
    if (x.len / k >= 256 and n >= 1024 and k >= 1024) {
        var task = DenseTask{ .x = x, .weight = weight, .bias = bias, .dst = out };
        dispatch_apply_f(DenseTask.jobs, null, &task, DenseTask.compute);
        return;
    }
    std.debug.assert(weight.len == k * n and x.len % k == 0 and out.len == x.len / k * n);
    gemm(x.len / k, n, k, x, k, weight, k, true, out, n, 1, 0);
    addRows(out, bias);
}
pub fn leaky(x: []f32, slope: f32) void {
    for (x) |*v| v.* = @max(v.*, 0) + slope * @min(v.*, 0);
}
pub fn tanh(x: []f32) void {
    vvtanhf(x.ptr, x.ptr, &ci(x.len));
}
pub fn exp(x: []f32) void {
    vvexpf(x.ptr, x.ptr, &ci(x.len));
}
pub fn mish(x: []f32, tmp: []f32) void {
    vvexpf(tmp.ptr, x.ptr, &ci(x.len));
    for (x, tmp[0..x.len]) |*v, e| {
        const t = e + 1;
        v.* *= 1 - 2 / (t * t + 1);
    }
}
pub fn gelu(x: []f32, tmp: []f32, comptime approximate: bool) void {
    if (approximate) {
        for (x, tmp) |v, *t| t.* = 0.7978845608028654 * (v + 0.044715 * v * v * v);
        tanh(tmp);
    } else {
        for (x, tmp) |v, *t| t.* = v * 0.7071067811865475;
        for (tmp) |*v| v.* = erff(v.*);
    }
    for (x, tmp) |*v, t| v.* = v.* * 0.5 * (1 + t);
}
pub fn norm(x: []const f32, dst: []f32, gamma: []const f32, beta: []const f32, eps: f32, residual_scale: bool) void {
    const n = gamma.len;
    std.debug.assert(n > 0 and beta.len == n and x.len == dst.len and n % 8 == 0);
    const V = @Vector(8, f32);
    var off: usize = 0;
    while (off < x.len) : (off += n) {
        const row = x[off..][0..n];
        var sum: V = @splat(0);
        var j: usize = 0;
        while (j < n) : (j += 8) sum += @as(V, row[j..][0..8].*);
        const mean: V = @splat(@reduce(.Add, sum) / fl(n));
        var varsum: V = @splat(0);
        j = 0;
        while (j < n) : (j += 8) {
            const v = @as(V, row[j..][0..8].*) - mean;
            varsum = @mulAdd(V, v, v, varsum);
        }
        const inv: V = @splat(1 / @sqrt(@reduce(.Add, varsum) / fl(n) + eps));
        const extra: V = @splat(@as(f32, if (residual_scale) 1 else 0));
        j = 0;
        while (j < n) : (j += 8) {
            const v = (@as(V, row[j..][0..8].*) - mean) * inv;
            const g = extra + @as(V, gamma[j..][0..8].*);
            dst[off + j ..][0..8].* = v * g + @as(V, beta[j..][0..8].*);
        }
    }
}
fn softmax(s: []f32, n: usize) void {
    var i: usize = 0;
    while (i < s.len) : (i += n) {
        const row = s[i..][0..n];
        var max: f32 = undefined;
        vDSP_maxv(row.ptr, 1, &max, n);
        for (row) |*v| v.* -= max;
    }
    exp(s);
    i = 0;
    while (i < s.len) : (i += n) {
        const row = s[i..][0..n];
        var sum: f32 = undefined;
        vDSP_sve(row.ptr, 1, &sum, n);
        const inv = 1 / sum;
        for (row) |*v| v.* *= inv;
    }
}
pub const Relative = struct { keys: []const f32, values: []const f32 };
/// Single unpadded sequence. Process a head at a time to bound the score
/// matrix, including for long semantic sequences. VITS relative embeddings
/// are shared by the heads and zero outside the +/- 4 window.
pub fn attention(a: A, q: []const f32, k: []const f32, v: []const f32, out: []f32, width: usize, heads: usize, scale: f32, relative: ?Relative) !void {
    const d = width / heads;
    const m = q.len / width;
    const n = k.len / width;
    const scores = try a.alloc(f32, m * n);
    defer a.free(scores);
    const band = try a.alloc(f32, if (relative != null) m * 9 else 0);
    defer a.free(band);
    for (0..heads) |h| {
        const begin = h * d;
        gemm(m, n, d, q[begin..], width, k[begin..], width, true, scores, n, scale, 0);
        if (relative) |rel| {
            std.debug.assert(n == m);
            gemm(m, 9, d, q[begin..], width, rel.keys, d, true, band, 9, scale, 0);
            for (0..m) |i| {
                for (i -| 4..@min(n, i + 5)) |j| scores[i * n + j] += band[i * 9 + j + 4 - i];
            }
        }
        softmax(scores, n);
        gemm(m, d, n, scores, n, v[begin..], width, false, out[begin..], width, 1, 0);
        if (relative) |rel| {
            @memset(band, 0);
            for (0..m) |i| {
                for (i -| 4..@min(n, i + 5)) |j| band[i * 9 + j + 4 - i] = scores[i * n + j];
            }
            gemm(m, d, 9, band, 9, rel.values, d, false, out[begin..], width, 1, 1);
        }
    }
}

/// PyTorch [out, in, kernel] -> [out, kernel, in] for contiguous windows.
pub fn packKernel(a: A, w: []const f32, channels: usize, kernel: usize) ![]f32 {
    const reordered = try a.alloc(f32, w.len);
    for (0..w.len / (channels * kernel)) |o| {
        const offset = o * channels * kernel;
        for (0..channels) |c| for (0..kernel) |k| {
            reordered[offset + k * channels + c] = w[offset + c * kernel + k];
        };
    }
    return reordered;
}
/// SAME zero padding, odd kernel. A bounded im2col workspace avoids making
/// a whole expanded copy of long utterances at the final sample rate.
pub fn conv(a: A, x: []const f32, w: []const f32, b: []const f32, y: []f32, kernel: usize, dilation: usize, groups: usize) !void {
    const n = b.len;
    const c = w.len / n / kernel;
    const frames = x.len / (c * groups);
    const k = c * kernel;
    const tile = @min(frames, @as(usize, 2048));
    std.debug.assert(frames * n == y.len and x.len == frames * c * groups and n % groups == 0);
    if (kernel == 1 and groups == 1) return dense(x, w, b, y);
    const buf = try a.alloc(f32, tile * k);
    defer a.free(buf);
    const half = (kernel / 2) * dilation;
    const nc = n / groups;
    for (0..groups) |g| {
        var start: usize = 0;
        while (start < frames) : (start += tile) {
            const len = @min(tile, frames - start);
            for (0..len) |i| {
                const base = start + i;
                for (0..kernel) |tap| {
                    const dst = buf[i * k + tap * c ..][0..c];
                    const frame = (base + tap * dilation) -% half;
                    if (frame >= frames) @memset(dst, 0) else @memcpy(dst, x[(frame * groups + g) * c ..][0..c]);
                }
            }
            gemm(len, nc, k, buf, k, w[g * nc * k ..], k, true, y[start * n + g * nc ..], n, 1, 0);
        }
    }
    addRows(y, b);
}
extern fn dispatch_apply_f(iterations: usize, queue: ?*anyopaque, context: *anyopaque, work: *const fn (*anyopaque, usize) callconv(.c) void) void;

/// DiT has 16 independent, 64-wide heads. Four disjoint lanes share a
/// bounded score buffer. Tiling queries keeps the softmax rows in cache.
pub const DiTHeads = struct {
    q: []const f32,
    k: []const f32,
    v: []const f32,
    out: []f32,
    scores: []f32,

    const lanes = 4;
    const tile = 192;
    pub fn capacity(n: usize) usize {
        return n * @min(tile, n) * lanes;
    }
    fn compute(ctx: *anyopaque, lane: usize) callconv(.c) void {
        const s: *const DiTHeads = @ptrCast(@alignCast(ctx));
        const n = s.q.len / 1024;
        const data = s.scores[lane * (s.scores.len / lanes) ..][0 .. s.scores.len / lanes];
        for (0..16 / lanes) |j| {
            const k0 = (lane * (16 / lanes) + j) * 64;
            var i: usize = 0;
            while (i < n) : (i += tile) {
                const rows = @min(tile, n - i);
                const scores = data[0 .. rows * n];
                const offset = i * 1024 + k0;
                gemm(rows, n, 64, s.q[offset..], 1024, s.k[k0..], 1024, true, scores, n, 0.125, 0);
                softmax(scores, n);
                gemm(rows, 64, n, scores, n, s.v[k0..], 1024, false, s.out[offset..], 1024, 1, 0);
            }
        }
    }
    pub fn run(heads: DiTHeads) void {
        var work = heads;
        dispatch_apply_f(lanes, null, &work, compute);
    }
};

const DenseTask = struct {
    x: []const f32,
    weight: []const f32,
    bias: []const f32,
    dst: []f32,
    const jobs = 2;
    fn compute(ctx: *anyopaque, lane: usize) callconv(.c) void {
        const s: *const DenseTask = @ptrCast(@alignCast(ctx));
        const n = s.bias.len;
        const k = s.weight.len / n;
        const m = s.x.len / k;
        const first = lane * m / jobs;
        const end = (lane + 1) * m / jobs;
        const out = s.dst[first * n .. end * n];
        gemm(end - first, n, k, s.x[first * k .. end * k], k, s.weight, k, true, out, n, 1, 0);
        addRows(out, s.bias);
    }
};
