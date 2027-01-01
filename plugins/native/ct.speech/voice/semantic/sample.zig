//! V5 的语义采样和声学噪声各自从 seed 起步，重用语义时不改变后者。
//! 这里实现 CPU 参考路径的 MT19937 及指数分布采样。
const std = @import("std");

pub const Random = struct {
    state: [624]u32 = undefined,
    index: usize = 624,

    pub fn init(seed: u32) Random {
        var random = Random{};
        random.state[0] = seed;
        for (1..624) |i| {
            const x = random.state[i - 1];
            random.state[i] = 1812433253 *% (x ^ (x >> 30)) +% @as(u32, @intCast(i));
        }
        return random;
    }
    pub fn next(self: *Random) u32 {
        if (self.index == 624) {
            for (0..624) |i| {
                const x = (self.state[i] & 0x80000000) | (self.state[(i + 1) % 624] & 0x7fffffff);
                const bit: u32 = if (x & 1 == 1) 0x9908b0df else 0;
                self.state[i] = self.state[(i + 397) % 624] ^ (x >> 1) ^ bit;
            }
            self.index = 0;
        }
        var z = self.state[self.index];
        self.index += 1;
        z ^= z >> 11;
        z ^= (z << 7) & 0x9d2c5680;
        z ^= (z << 15) & 0xefc60000;
        return z ^ (z >> 18);
    }
    fn exponential(self: *Random) f32 {
        const high: u64 = self.next();
        const bits = ((high << 32) | self.next()) & ((1 << 53) - 1);
        const uniform = @as(f64, @floatFromInt(bits)) * 0x1.0p-53;
        return @floatCast(-@log(1 - uniform));
    }
};

pub const Parameters = struct {
    seed: u32 = 42,
    top_k: u32 = 15,
    top_p: f32 = 1,
    temperature: f32 = 1,
    pub fn check(self: Parameters) !void {
        if (self.seed > 0x7fffffff or self.top_k < 1 or self.top_k > 100 or
            !(self.top_p >= 0 and self.top_p <= 1) or !(self.temperature >= 0.05 and self.temperature <= 2))
            return error.BadSpeechParameter;
    }
};

const Entry = struct {
    score: f32,
    id: usize,
    fn larger(_: void, a: Entry, b: Entry) bool {
        if (a.score == b.score) return a.id < b.id;
        return a.score > b.score;
    }
};

pub const Sampler = struct {
    const eos = 1024;
    rng: Random,
    seen: [1025]bool = @splat(false),
    params: Parameters,

    pub fn init(params: Parameters, prompt: []const i64) Sampler {
        var s = Sampler{ .rng = Random.init(params.seed), .params = params };
        for (prompt) |id| s.seen[@intCast(id)] = true;
        return s;
    }

    pub fn draw(self: *Sampler, scores: *[1025]f32, step: usize) !?i64 {
        const n: usize = if (step < 11) eos else eos + 1;
        var order: [1025]Entry = undefined;
        for (scores[0..n], 0..) |*score, i| {
            if (!std.math.isFinite(score.*)) return error.InvalidSpeechPrediction;
            if (self.seen[i]) score.* = if (score.* < 0) score.* * 1.35 else score.* / 1.35;
            order[i] = .{ .score = score.*, .id = i };
        }
        std.mem.sortUnstable(Entry, order[0..n], {}, Entry.larger);
        if (order[0].id == eos) return null;
        const maximum = order[0].score;
        const limit = self.params.top_p;
        // 上游先做按概率质量的截断，之后加温度，再按名次截断。至少保留第一名。
        if (limit < 1) {
            var total: f64 = 0;
            for (order[0..n]) |entry| total += @exp(entry.score - maximum);
            var sum: f64 = 0;
            for (order[0..n], 0..) |entry, i| {
                sum += @exp(entry.score - maximum);
                if (i != 0 and sum > total * limit) scores[entry.id] = -std.math.inf(f32);
            }
        }
        const pivot = order[self.params.top_k - 1].score;
        const t = self.params.temperature;
        var best: f32 = -1;
        var id: usize = 0;
        for (scores[0..n], 0..) |score, i| {
            // 包括淘汰的候选，每个都要消耗一个指数随机数，才能保持下一步采样的种子位置。
            const q = self.rng.exponential();
            if (score < pivot) continue;
            // 相同的 softmax 分母不会改变最大项的下标。
            const ratio = @exp(score / t - maximum / t) / q;
            if (ratio > best) {
                best = ratio;
                id = i;
            }
        }
        if (id == eos) return null;
        self.seen[id] = true;
        return @intCast(id);
    }
};

test "CPU 采样流与公开参考实现的首组指数随机数一致" {
    var rng = Random.init(42);
    for ([_]f32{ 0.05991402, 0.06497613, 0.13191678, 0.05401295, 0.74691067 }) |expected|
        try std.testing.expectApproxEqAbs(expected, rng.exponential(), 1e-7);
}

test "语义采样在第 12 步开始允许结束，重复提示只扣一次分" {
    var s = Sampler.init(.{ .top_k = 1 }, &.{ 3, 3, 3 });
    var row: [1025]f32 = @splat(-3);
    row[1024] = 5;
    row[3] = 2.7;
    row[9] = 1.9;
    try std.testing.expectEqual(@as(?i64, 3), try s.draw(&row, 10));
    try std.testing.expectEqual(@as(?i64, null), try s.draw(&row, 11));
}
