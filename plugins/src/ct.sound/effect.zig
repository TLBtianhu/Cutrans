//! Turn a causal, stateful processor into one that can be asked for any
//! moment. Time is cut into fixed blocks. Every block is rendered by its own
//! voice, started from silence a known distance earlier, and neighbouring
//! voices overlap for a few milliseconds. A sample therefore depends on the
//! input around it and on nothing else: not on where playback began, on the
//! block length, or on which window asked first.
//!
//! Voices are kept between calls because playback asks for the next block
//! almost every time. The kept input is compared with the new input, so an
//! edit upstream or another insert using the same effect starts over.
const std = @import("std");
const ct = @import("cutrans");
const processor = @import("processor");
const book = processor.book;
const d = processor.core;
const engines = processor.engines;
const warmth = processor.warmth;
const heap = processor.heap;
pub const Id = book.Id;
pub const Values = book.Values;

const Window = ct.audio.Window;
const Block = ct.audio.Block;
const Processor = ct.audio.Processor;

/// Interleaved frames at known positions. Grows at the end, forgets the start.
const Tape = struct {
    memory: []f32 = &.{},
    offset: usize = 0,
    first: i64 = 0,
    frames: usize = 0,
    channels: usize = 0,

    fn end(t: *const Tape) i64 {
        return t.first + @as(i64, @intCast(t.frames));
    }
    fn at(t: *const Tape, frame: i64) [*]const f32 {
        return t.memory.ptr + t.offset + @as(usize, @intCast(frame - t.first)) * t.channels;
    }
    fn clear(t: *Tape, first: i64, channels: usize) void {
        t.offset = 0;
        t.first = first;
        t.frames = 0;
        t.channels = channels;
    }
    fn forget(t: *Tape, before: i64) void {
        if (before <= t.first) return;
        const n: usize = @min(t.frames, @as(usize, @intCast(before - t.first)));
        t.offset += n * t.channels;
        t.first += @intCast(n);
        t.frames -= n;
    }
    fn extend(t: *Tape, frames: usize) ![]f32 {
        const used = t.frames * t.channels;
        const need = used + frames * t.channels;
        if (t.offset + need > t.memory.len) {
            const held = t.memory[t.offset..][0..used];
            // Twice the window means one move per window, not one per block.
            if (2 * need > t.memory.len) {
                const next = try heap.alloc(f32, 2 * need);
                @memcpy(next[0..used], held);
                heap.free(t.memory);
                t.memory = next;
            } else std.mem.copyForwards(f32, t.memory[0..used], held);
            t.offset = 0;
        }
        t.frames += frames;
        return t.memory[t.offset + used ..][0 .. frames * t.channels];
    }
    fn matches(t: *const Tape, w: Window, samples: [*]const f32, channels: usize) bool {
        if (channels != t.channels or w.first < t.first or w.first > t.end()) return false;
        const n: usize = @min(w.frames, @as(usize, @intCast(t.end() - w.first)));
        const bytes = n * channels * @sizeOf(f32);
        return std.mem.eql(u8, @as([*]const u8, @ptrCast(t.at(w.first)))[0..bytes], @as([*]const u8, @ptrCast(samples))[0..bytes]);
    }
    fn free(t: *Tape) void {
        heap.free(t.memory);
        t.* = .{};
    }
};

pub fn Effect(comptime id: Id) type {
    return struct {
        const Engine = engines.Engine(id);
        const spec = book.spec(id).*;

        const Voice = struct { block: i64, pos: i64, pairs: []*Engine };

        const Run = struct {
            refs: std.atomic.Value(u32) = .init(1),
            busy: std.atomic.Value(bool) = .init(false),
            values: Values = @splat(0),
            bpm: f64 = 0,
            rate: u32 = 0,
            input: Tape = .{},
            side: Tape = .{},
            output: Tape = .{},
            keyed: bool = false,
            voices: std.ArrayList(Voice) = .empty,
            spare: std.ArrayList([]*Engine) = .empty,

            fn drop(run: *Run) void {
                if (run.refs.fetchSub(1, .acq_rel) != 1) return;
                run.empty();
                heap.destroy(run);
            }
            fn empty(run: *Run) void {
                for (run.voices.items) |v| discard(v.pairs);
                for (run.spare.items) |pairs| discard(pairs);
                run.voices.deinit(heap);
                run.spare.deinit(heap);
                run.input.free();
                run.side.free();
                run.output.free();
            }
            fn discard(pairs: []*Engine) void {
                for (pairs) |e| e.destroy();
                heap.free(pairs);
            }

            fn start(run: *Run, p: *const Proc, block: i64) !*Voice {
                const wanted = (run.input.channels + 1) / 2;
                const pairs = run.spare.pop() orelse blk: {
                    const list = try heap.alloc(*Engine, wanted);
                    errdefer heap.free(list);
                    var made: usize = 0;
                    errdefer for (list[0..made]) |e| e.destroy();
                    while (made < wanted) : (made += 1) list[made] = try Engine.create(heap, @floatFromInt(p.base.rate), null);
                    break :blk list;
                };
                errdefer discard(pairs);
                const pos = block * p.grid - p.warm;
                for (pairs) |e| {
                    e.reset();
                    e.set(&p.values, p.bpm);
                    e.seek(pos);
                }
                try run.voices.append(heap, .{ .block = block, .pos = pos, .pairs = pairs });
                return &run.voices.items[run.voices.items.len - 1];
            }

            /// Feed a voice up to input frame `until`. Output frames at and
            /// after `from` are added with this voice's share of the overlap.
            fn feed(run: *Run, p: *const Proc, v: *Voice, until: i64, from: i64, out: ?[]f32) void {
                const channels = run.input.channels;
                const lag: i64 = p.base.latency;
                const n: usize = @intCast(until - v.pos);
                const input = run.input.at(v.pos);
                const key: ?[*]const f32 = if (run.keyed) run.side.at(v.pos) else null;
                const sides = run.side.channels;
                const head = v.block * p.grid;
                const tail = head + p.grid;
                for (v.pairs, 0..) |e, pair| {
                    const l = 2 * pair;
                    const r = @min(l + 1, channels - 1);
                    const sl = if (sides == 0) 0 else @min(l, sides - 1);
                    const sr = if (sides == 0) 0 else @min(l + 1, sides - 1);
                    for (0..n) |i| {
                        const x = input + i * channels;
                        const aux: ?d.Pair = if (key) |k| .{ k[i * sides + sl], k[i * sides + sr] } else null;
                        const y = e.tick(.{ x[l], x[r] }, aux, false);
                        const frame = v.pos + @as(i64, @intCast(i)) - lag;
                        if (out == null or frame < from) continue;
                        const target = out.?[@as(usize, @intCast(frame - from)) * channels ..];
                        const w = share(frame, head, tail, p.fade);
                        target[l] += @floatCast(y[0] * w);
                        if (r != l) target[r] += @floatCast(y[1] * w);
                    }
                }
                v.pos = until;
            }
            fn share(frame: i64, head: i64, tail: i64, fade: i64) f64 {
                if (frame < head) return 0;
                if (frame < head + fade) return (d.fp(frame - head) + 0.5) / d.fp(fade);
                if (frame < tail) return 1;
                return 1 - (d.fp(frame - tail) + 0.5) / d.fp(fade);
            }

            fn recycle(run: *Run, index: usize) !void {
                const v = run.voices.swapRemove(index);
                errdefer discard(v.pairs);
                try run.spare.append(heap, v.pairs);
            }
            fn restart(run: *Run, p: *const Proc, b: *const Block) !void {
                const pairs = (b.input.channels + 1) / 2;
                const same = run.rate == p.base.rate and (run.input.channels + 1) / 2 == pairs;
                while (run.voices.items.len != 0) try run.recycle(run.voices.items.len - 1);
                if (!same) while (run.spare.pop()) |old| discard(old);
                run.values = p.values;
                run.bpm = p.bpm;
                run.rate = p.base.rate;
                run.keyed = b.sidechain.samples != null;
                run.input.clear(b.input.window.first, b.input.channels);
                run.side.clear(b.input.window.first, if (run.keyed) b.sidechain.channels else 0);
                run.output.clear(b.window.first, b.input.channels);
            }

            fn process(run: *Run, p: *const Proc, b: *const Block) !void {
                const w = b.input.window;
                const input = b.input.samples orelse return error.MissingInput;
                const until = w.first + w.frames;
                const target = b.window;
                const last = target.first + target.frames;
                const known = run.rate == p.base.rate and run.bpm == p.bpm and std.mem.eql(f64, &run.values, &p.values) and
                    run.keyed == (b.sidechain.samples != null) and run.input.matches(w, input, b.input.channels) and
                    (!run.keyed or run.side.matches(w, b.sidechain.samples.?, b.sidechain.channels)) and
                    target.first >= run.output.first and target.first <= run.output.end();
                if (!known) try run.restart(p, b);
                run.input.forget(w.first);
                run.side.forget(w.first);
                if (until > run.input.end()) {
                    const skip: usize = @intCast(run.input.end() - w.first);
                    const more: usize = @intCast(until - run.input.end());
                    @memcpy(try run.input.extend(more), input[skip * b.input.channels ..][0 .. more * b.input.channels]);
                    if (run.keyed) @memcpy(try run.side.extend(more), b.sidechain.samples.?[skip * b.sidechain.channels ..][0 .. more * b.sidechain.channels]);
                }
                run.output.forget(target.first);
                if (last > run.output.end()) {
                    const from = run.output.end();
                    const out = try run.output.extend(@intCast(last - from));
                    @memset(out, 0);
                    var block = @divFloor(from - p.fade, p.grid);
                    while (block <= @divFloor(last - 1, p.grid)) : (block += 1) {
                        const begin = @max(from, block * p.grid);
                        const finish = @min(last, (block + 1) * p.grid + p.fade);
                        if (begin >= finish) continue;
                        const v = try run.voice(p, block, begin + p.base.latency);
                        run.feed(p, v, finish + p.base.latency, from, out);
                    }
                    // Playback goes on from here. Warm the next voice along the
                    // way, so that no single block has to pay for all of it.
                    if (known) while (block * p.grid - p.warm < last + p.base.latency) : (block += 1) {
                        const v = try run.voice(p, block, last + p.base.latency);
                        if (v.pos < last + p.base.latency) run.feed(p, v, last + p.base.latency, 0, null);
                    };
                    var i = run.voices.items.len;
                    while (i > 0) {
                        i -= 1;
                        if ((run.voices.items[i].block + 1) * p.grid + p.fade <= last) try run.recycle(i);
                    }
                }
                const samples = @as(usize, target.frames) * b.input.channels;
                @memcpy(b.output[0..samples], run.output.at(target.first)[0..samples]);
            }
            /// A voice whose next output is no later than `ready`.
            fn voice(run: *Run, p: *const Proc, block: i64, ready: i64) !*Voice {
                for (run.voices.items, 0..) |*v, i| {
                    if (v.block != block) continue;
                    if (v.pos <= ready) {
                        return v;
                    }
                    try run.recycle(i);
                    break;
                }
                return run.start(p, block);
            }
        };

        pub const Proc = extern struct {
            base: Processor,
            run: *Run,
            values: Values,
            bpm: f64,
            grid: i64,
            warm: i64,
            fade: i64,

            fn release(raw: ?*anyopaque) callconv(.c) void {
                const p: *Proc = @ptrCast(@alignCast(raw));
                p.run.drop();
                heap.destroy(p);
            }
            fn process(raw: *const Processor, b: *const Block) callconv(.c) c_int {
                const p: *const Proc = @ptrCast(raw);
                if (b.input.channels == 0 or b.input.window.first != b.window.first - raw.history or
                    b.input.window.frames != b.window.frames + raw.history + raw.latency) return 0;
                if (p.run.busy.cmpxchgStrong(false, true, .acquire, .monotonic) == null) {
                    defer p.run.busy.store(false, .release);
                    p.run.process(p, b) catch return 0;
                    return 1;
                }
                // Another reader is using the kept voices. The answer is the
                // same without them, only slower.
                var fresh = Run{};
                defer fresh.empty();
                fresh.process(p, b) catch return 0;
                return 1;
            }
        };

        fn releaseRun(raw: ?*anyopaque) callconv(.c) void {
            const run: *Run = @ptrCast(@alignCast(raw));
            run.drop();
        }
        const run_type = "ct.sound.run." ++ @tagName(id);

        fn keep(c: ct.Call) ?*Run {
            const state = c.raw.state;
            const kept = c.get(state, "run");
            if (c.kind(kept) == ct.abi.CT_RESOURCE) {
                if (c.handle(kept, run_type)) |raw| return @ptrCast(@alignCast(raw));
                return null;
            }
            const run = heap.create(Run) catch return null;
            run.* = .{};
            const value = c.resource(run_type, run, 1 << 22, releaseRun, null);
            if (value == null) {
                run.drop();
                return null;
            }
            c.put(state, "run", value);
            return run;
        }

        pub fn render(raw: *ct.CT, values: ct.Value) ct.Value {
            const c = ct.Call{ .raw = raw };
            const rate = c.number(raw.request, "rate");
            if (!(rate >= 8000 and rate <= 384000)) return c.fail("采样率须在 8000 到 384000 之间");
            const v = processor.read(id, c, values);
            const bpm = processor.tempo(c, values);
            const seconds = warmth.seconds(id, &v, bpm);
            const warm: i64 = @intFromFloat(@ceil(seconds * rate));
            const grid: i64 = @intFromFloat(@ceil(std.math.clamp(seconds, 0.25, 4) * rate));
            const fade: i64 = @intFromFloat(@ceil(0.02 * rate));
            const run = keep(c) orelse return c.fail("无法建立效果器状态");
            const p = heap.create(Proc) catch return c.fail("无法建立效果器");
            _ = run.refs.fetchAdd(1, .monotonic);
            p.* = .{
                .base = .{
                    .rate = @intFromFloat(rate),
                    .history = @intCast(warm + grid + fade),
                    .latency = @intCast(spec.samples(rate)),
                    .sidechain = if (spec.aux) ct.audio.side_optional else ct.audio.side_none,
                    .process = Proc.process,
                },
                .run = run,
                .values = v,
                .bpm = bpm,
                .grid = grid,
                .warm = warm,
                .fade = fade,
            };
            return ct.audio.publish(c, &p.base, @sizeOf(Proc), Proc.release) orelse {
                Proc.release(p);
                return c.fail("无法发布效果器");
            };
        }
    };
}
