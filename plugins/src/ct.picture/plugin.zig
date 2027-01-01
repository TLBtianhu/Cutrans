//! ct.picture: a list of picture effects, applied from top to bottom.
const std = @import("std");
const ct = @import("cutrans");
const im = @import("image.zig");
const fx = @import("effects.zig");
const cube = @import("cube.zig");
const V = ct.Value;
const P = im.P;

const input = @import("source");
const text = input.text;
const read = input.read;
const bytes = input.bytes;

fn hex(s: []const u8) P {
    var v = [4]f32{ 0, 0, 0, 1 };
    if (s.len != 7 and s.len != 9) return v;
    for (0..(s.len - 1) / 2) |i| v[i] = im.f(std.fmt.parseInt(u8, s[1 + 2 * i ..][0..2], 16) catch 0) / 255;
    return v;
}
/// The settings of one effect are an object with the names of its Zig fields.
fn settings(comptime T: type, c: ct.Call, row: V, name: [*:0]const u8) T {
    const o = c.get(row, name);
    var out = T{};
    inline for (@typeInfo(T).@"struct".field_names) |key| {
        const F = @FieldType(T, key);
        const value = c.get(o, key);
        if (c.kind(value) != ct.abi.CT_NONE) @field(out, key) = switch (@typeInfo(F)) {
            .float => @floatCast(c.scalar(value)),
            .bool => c.scalar(value) != 0,
            .@"enum" => std.meta.stringToEnum(F, text(c, o, key)) orelse @field(out, key),
            else => hex(text(c, o, key)),
        };
    }
    if (@hasDecl(T, "percent")) inline for (T.percent) |key| {
        if (c.kind(c.get(o, key)) != ct.abi.CT_NONE) @field(out, key) *= 0.01;
    };
    return out;
}
const Kind = enum { grade, lut, blur, sharpen, glow, lens, vignette, grain, screen, pixel, dots, key, matte, outline, shadow, duotone, shake, glitch, mirror, fill };

fn table(c: ct.Call, id: u64) !cube.Table {
    const source = c.data(c.asset(id)) orelse return error.NoTable;
    const size = cube.sizeOf(source) orelse return error.NotATable;
    const want = size * size * size * @sizeOf([3]f32);
    // Reading the text takes longer than using it. Keep the numbers for the
    // next frame, under the content they came from.
    var name: [32]u8 = undefined;
    const label = std.fmt.bufPrintSentinel(&name, "lut{x}", .{std.hash.Wyhash.hash(0, source)}, 0) catch unreachable;
    if (bytes(c, c.get(c.state(), label.ptr), want)) |old| return .{ .size = size, .cells = @as([*]const [3]f32, @ptrCast(@alignCast(old.ptr)))[0 .. size * size * size] };
    const kept = c.buffer(want) orelse return error.OutOfMemory;
    const cells = @as([*][3]f32, @ptrCast(@alignCast(kept.bytes.ptr)))[0 .. size * size * size];
    if (!cube.read(source, cells)) return error.NotATable;
    c.put(c.state(), label.ptr, kept.value);
    return .{ .size = size, .cells = cells };
}

export fn ct_render(raw_call: *ct.CT, values: V) V {
    const c: ct.Call = .{ .raw = raw_call };
    const id: u64 = @intFromFloat(c.number(values, "source"));
    const signal = text(c, c.request(), "signal");
    const wants_picture = !std.mem.eql(u8, signal, "audio");
    const wants_sound = !std.mem.eql(u8, signal, "image");
    const out = c.object();
    if (wants_picture) {
        const w: usize = @intFromFloat(c.number(c.request(), "width"));
        const h: usize = @intFromFloat(c.number(c.request(), "height"));
        const result = c.buffer(w * h * 4) orelse return c.fail("内存不足");
        const pixels = result.bytes;
        if (id != 0) {
            const source = bytes(c, read(c, id, "image"), w * h * 4) orelse return c.fail("读不到来源画面");
            paint(c, values, source, pixels, w, h) catch |err| return switch (err) {
                error.NotATable => c.fail("颜色表要用 .cube 格式的三维表"),
                error.NoMatte => c.fail("读不到遮罩画面"),
                else => c.fail("画面效果内存不足"),
            };
        }
        c.put(out, "image", result.value);
    }
    if (wants_sound) {
        const format = if (id == 0) null else c.format(id);
        const av = format != null and ct.equal(format.?, "ct.av");
        const sound = if (av) read(c, id, "audio") else silence(c);
        if (sound == null) return c.fail("读不到来源声音");
        c.put(out, "audio", sound);
    }
    return out;
}
fn silence(c: ct.Call) V {
    const frames = c.number(c.request(), "frames");
    if (!(frames >= 1)) return null;
    const pcm = c.buffer(@intFromFloat(frames * 4)) orelse return null;
    return ct.audio.value(c, pcm.value, 1, 0);
}
fn paint(c: ct.Call, values: V, source: []const u8, pixels: []u8, w: usize, h: usize) !void {
    const chain = c.get(values, "chain");
    const time = c.number(c.request(), "t");
    var m: ?im.Image = null;
    defer if (m) |x| x.free();
    for (0..c.count(chain)) |i| {
        const row = c.at(chain, i);
        const kind = std.meta.stringToEnum(Kind, text(c, row, "effect")) orelse continue;
        const amount: f32 = @floatCast(std.math.clamp(c.number(row, "amount") * ct.audio.curveValue(c, c.get(row, "keys"), "amount", time, 1), 0, 1));
        if (c.number(row, "off") != 0 or amount <= 0) continue;
        if (m == null) {
            m = try im.Image.create(w, h);
            m.?.load(source);
        }
        const p = m.?;
        const before = if (amount < 1) try p.copy() else null;
        defer if (before) |b| b.free();
        switch (kind) {
            .grade => try fx.grade(p, settings(fx.Grade, c, row, "grade")),
            .lut => {
                const asset = c.number(c.get(row, "lut"), "table");
                if (asset > 0) fx.table(p, try table(c, @intFromFloat(asset)));
            },
            .blur => try fx.blur(p, settings(fx.Blur, c, row, "blur")),
            .sharpen => try fx.sharpen(p, settings(fx.Sharpen, c, row, "sharpen")),
            .glow => try fx.glow(p, settings(fx.Glow, c, row, "glow")),
            .lens => try fx.lens(p, settings(fx.Lens, c, row, "lens")),
            .vignette => fx.vignette(p, settings(fx.Vignette, c, row, "vignette")),
            .grain => fx.grain(p, settings(fx.Grain, c, row, "grain"), time),
            .screen => fx.screen(p, settings(fx.Screen, c, row, "screen")),
            .pixel => try fx.pixel(p, settings(fx.Pixel, c, row, "pixel")),
            .dots => try fx.dots(p, settings(fx.Dots, c, row, "dots")),
            .key => fx.key(p, settings(fx.Key, c, row, "key")),
            .matte => {
                const o = c.get(row, "matte");
                const id: u64 = @intFromFloat(c.number(o, "source"));
                if (id != 0) fx.matte(p, bytes(c, read(c, id, "image"), w * h * 4) orelse return error.NoMatte, settings(fx.Matte, c, row, "matte"));
            },
            .outline => try fx.outline(p, settings(fx.Outline, c, row, "outline")),
            .shadow => try fx.shadow(p, settings(fx.Shadow, c, row, "shadow")),
            .duotone => fx.duotone(p, settings(fx.Duotone, c, row, "duotone")),
            .shake => try fx.shake(p, settings(fx.Shake, c, row, "shake"), time),
            .glitch => try fx.glitch(p, settings(fx.Glitch, c, row, "glitch"), time),
            .mirror => try fx.mirror(p, settings(fx.Mirror, c, row, "mirror")),
            .fill => fx.fill(p, settings(fx.Fill, c, row, "fill")),
        }
        if (before) |b| fx.mix(p, b, amount);
    }
    if (m) |x| x.save(pixels) else @memcpy(pixels, source);
}
export fn ct_validate(raw_call: *ct.CT, values: V) V {
    const c: ct.Call = .{ .raw = raw_call };
    const chain = c.get(values, "chain");
    for (0..c.count(chain)) |i| {
        const keys = c.get(c.at(chain, i), "keys");
        for (1..@max(1, c.count(keys))) |k| {
            if (c.number(c.at(keys, k), "t") <= c.number(c.at(keys, k - 1), "t")) return c.str("强度关键帧的时间须递增");
        }
    }
    return null;
}
