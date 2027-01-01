// Encoder-decoder weights and gate order match the installed g2p_en checkpoint.
const std = @import("std");
const c = @import("common.zig");
const width = 256;
const hidden = [width]f32;
const gates = [width * 3]f32;
const Slice = []const f32;
const Reader = struct {
    data: Slice,
    fn take(r: *Reader, size: usize) !Slice {
        if (r.data.len < size) return error.BadDictionary;
        const part = r.data[0..size];
        r.data = r.data[size..];
        return part;
    }
};
fn dot(x: *const hidden, y: Slice) f32 {
    var sum: f32 = 0;
    for (x, y[0..width]) |a, b| sum += a * b;
    return sum;
}
fn sigmoid(v: f32) f32 {
    return 1 / (1 + @exp(-v));
}
const Cell = struct {
    emb: Slice,
    w_in: Slice,
    w_h: Slice,
    b_in: Slice,
    b_h: Slice,
    fn load(r: *Reader, rows: usize) !Cell {
        return .{ .emb = try r.take(width * rows), .w_in = try r.take(3 * width * width), .w_h = try r.take(3 * width * width), .b_in = try r.take(3 * width), .b_h = try r.take(3 * width) };
    }
    fn step(cell: Cell, idx: usize, h: *hidden) void {
        const x = cell.emb[width * idx ..][0..width];
        var gi: gates = undefined;
        var gh: gates = undefined;
        for (0..width * 3) |i| {
            gi[i] = dot(x, cell.w_in[i * width ..]) + cell.b_in[i];
            gh[i] = dot(h, cell.w_h[i * width ..]) + cell.b_h[i];
        }
        for (0..width) |i| {
            const reset = sigmoid(gi[i] + gh[i]);
            const update = sigmoid(gi[i + width] + gh[i + width]);
            const next = std.math.tanh(gi[i + 2 * width] + reset * gh[i + 2 * width]);
            h[i] = (1 - update) * next + update * h[i];
        }
    }
};
pub const Model = struct {
    enc: Cell,
    dec: Cell,
    fc: Slice,
    bias: Slice,
    labels: []const c.Str,
    pub fn load(a: c.A, dir: c.Str) !Model {
        const bytes = try c.read(a, dir, "gru.f32");
        if (bytes.len % 4 != 0) return error.BadDictionary;
        var r = Reader{ .data = std.mem.bytesAsSlice(f32, bytes) };
        const m = Model{ .enc = try Cell.load(&r, 29), .dec = try Cell.load(&r, 74), .fc = try r.take(74 * width), .bias = try r.take(74), .labels = try c.lines(a, dir, "gru.txt", 74) };
        if (r.data.len != 0) return error.BadDictionary;
        return m;
    }
    pub fn predict(self: Model, o: *c.Output, word: c.Str) !void {
        var h: hidden = @splat(0);
        for (word) |b| self.enc.step(if (std.ascii.isLower(b)) b - 'a' + 3 else 1, &h);
        self.enc.step(2, &h);
        var index: usize = 2;
        for (0..20) |_| {
            self.dec.step(index, &h);
            var best = -std.math.inf(f32);
            for (self.bias, 0..) |b, i| {
                const logit = b + dot(&h, self.fc[i * width ..]);
                if (logit > best) {
                    index = i;
                    best = logit;
                }
            }
            if (index == 3) break;
            if (index == 0 or index == 2) continue;
            try o.put(self.labels[index]);
        }
    }
};
