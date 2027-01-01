//! Local Qwen3 forced alignment and Silero voice activity detection.
//! Pass the Models directory, 48 kHz mono PCM, and the actual spoken
//! transcript. Returned buffers belong to the allocator of each call.
const std = @import("std");
const b = @import("files");
const Aligner = @import("qwen.zig").Aligner;
const ct = @import("cutrans");
const Tokenizer = @import("bpe.zig").Tokenizer;
const words = @import("words.zig");
const timing = @import("timing.zig");
pub const Vad = @import("vad.zig").Vad;
pub const Segment = @import("vad.zig").Segment;

pub const Word = struct {
    /// Half-open byte range in the original UTF-8 text.
    first: usize,
    last: usize,
    /// Half-open sample range at 48 kHz.
    sample: usize,
    end: usize,
    unstable: bool,
    short: bool,
};

const Pairs = @import("runtime.zig").Table(Tokenizer, "qwen3-align-bpe/1");
pub const Engine = struct {
    allocator: b.A,
    tokenizer: Pairs.Handle,
    model: Aligner,

    pub fn init(call: *ct.CT, allocator: b.A, dir: b.S) !Engine {
        const path = try std.fs.path.join(allocator, &.{ dir, "Qwen3-ForcedAligner-0.6B-bf16" });
        defer allocator.free(path);
        const tokenizer = try Pairs.open(call, path);
        errdefer tokenizer.close();
        return .{
            .allocator = allocator,
            .model = try Aligner.init(call, allocator, path),
            .tokenizer = tokenizer,
        };
    }

    pub fn deinit(self: *Engine) void {
        self.model.deinit();
        self.tokenizer.close();
        self.* = undefined;
    }

    pub fn alignWords(self: *const Engine, a: b.A, pcm48mono: []const f32, text: b.S, language: b.S) ![]const Word {
        if (text.len > 6400) return error.SplitLongSentence;
        var scratch = std.heap.ArenaAllocator.init(self.allocator);
        defer scratch.deinit();
        const tmp = scratch.allocator();
        const spans = try words.split(tmp, text, language);
        if (spans.len == 0) return &.{};
        const ids = try self.tokenizer.value.data.encode(tmp, text, spans);
        const bounds = try tmp.alloc(u32, 2 * spans.len);
        const estimates = try tmp.alloc(timing.Estimate, bounds.len);
        @memset(estimates, .{});
        for (timing.pads16) |pad| {
            try self.model.predict(pcm48mono, pad, ids, bounds);
            for (bounds) |*x| {
                if (x.* >= 5000) return error.UnstableAlignment;
                x.* *= 80;
            }
            try timing.repair(tmp, bounds);
            for (estimates, bounds) |*t, ms| t.add(ms, pad);
        }
        const result = try a.alloc(Word, spans.len);
        for (result, spans, 0..) |*word, span, i| {
            const onset = estimates[2 * i];
            const offset = estimates[2 * i + 1];
            const start = onset.sample(pcm48mono.len - 1);
            const end = @max(start, offset.sample(pcm48mono.len));
            word.* = .{
                .first = span.first,
                .last = span.last,
                .sample = start,
                .end = end,
                .unstable = onset.spreadSeconds() > 0.085 or offset.spreadSeconds() > 0.10,
                .short = end - start < 15 * 48,
            };
        }
        return result;
    }
};
