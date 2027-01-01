const F = []const f32;
// CBLAS row-major C = X W^T. Input rows can overlap for convolution.
extern "c" fn cblas_sgemv(c_int, c_int, c_int, c_int, f32, [*]const f32, c_int, [*]const f32, c_int, f32, [*]f32, c_int) void;
pub fn product(x: F, w: F, y: []f32, m: c_int, n: c_int, k: c_int, pitch: c_int) void {
    // GEMM requires lda >= k. Apply a matrix-vector multiply for each
    // sliding window without materializing im2col.
    for (0..@intCast(m)) |i| {
        cblas_sgemv(101, 111, n, k, 1, w.ptr, k, x[i * @as(usize, @intCast(pitch)) ..].ptr, 1, 0, y[i * @as(usize, @intCast(n)) ..].ptr, 1);
    }
}

pub fn accumulate(weights: F, input: F, gates: []f32) void {
    const width: c_int = @intCast(input.len);
    cblas_sgemv(101, 111, @intCast(gates.len), width, 1, weights.ptr, width, input.ptr, 1, 1, gates.ptr, 1);
}
