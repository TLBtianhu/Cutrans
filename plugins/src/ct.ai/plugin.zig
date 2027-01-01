const std = @import("std");
const ct = @import("cutrans");
const Film = @import("Film.zig");
const Scene = @import("Scene.zig");

fn field(c: ct.Call, values: ct.Value, key: ct.String) u32 {
    // The action receives schema-checked integer fields.
    return @intFromFloat(c.number(values, key));
}

export fn landscape_generate(raw: *ct.CT, values: ct.Value, movie: bool) ct.Value {
    const c = ct.Call{ .raw = raw };
    const film = Film{
        .width = field(c, values, "width"),
        .height = field(c, values, "height"),
        .frames = if (movie) field(c, values, "frames") else 1,
        .fps = if (movie) field(c, values, "fps") else 1,
    };
    if (!film.valid(movie)) return c.fail("宽度 × 高度 × 帧数不能超过 2400 万，请降低分辨率或缩短片段");
    const prompt = c.slice(c.get(values, "prompt")) orelse "";
    if (prompt.len == 0) return c.fail("请填写山水主题，如“海上日落”或“月夜雪山”");

    if (!c.progress(0, "正在采样山脊")) return c.fail("生成已取消");
    const seed = field(c, values, "seed");
    const relief: f32 = @floatCast(c.number(values, "relief"));
    const motion: f32 = if (movie) @floatCast(c.number(values, "motion")) else 0;
    const scene = Scene.init(prompt, seed, relief, motion);
    const asset = c.buffer(film.fileBytes()) orelse return c.fail("生成素材缓冲区分配失败");
    film.begin(asset.bytes);
    for (0..film.frames) |index| {
        const frame: u32 = @intCast(index);
        if (!scene.draw(c, film, frame, asset.bytes[film.offset(frame)..])) return c.fail("生成已取消");
    }
    if (!c.progress(1, "正在暂存生成结果")) return c.fail("生成已取消");
    var title: [96]u8 = undefined;
    const label = std.fmt.bufPrintSentinel(&title, "山水-{d}-{d}x{d}.{s}", .{ seed, film.width, film.height, if (movie) "avi" else "bmp" }, 0) catch
        return c.fail("生成素材名称过长");
    const id = c.store(label.ptr, asset.value);
    if (id == 0) return c.fail("山水素材暂存失败");
    const next = c.clone(values) orelse return c.fail("无法创建生成提案");
    if (!c.putNumber(next, "result", @floatFromInt(id))) return c.fail("无法创建生成提案");
    return next;
}

fn frameIndex(c: ct.Call, values: ct.Value, film: Film) u32 {
    if (film.frames == 1) return 0;
    const t = c.number(c.request(), "t");
    const n = @floor(@max(0, t) * @as(f64, @floatFromInt(film.fps)));
    if (!std.math.isFinite(n)) return 0;
    const count: f64 = @floatFromInt(film.frames);
    if (n < count) return @intFromFloat(n);
    if (c.number(values, "loop") == 0) return film.frames - 1;
    return @intFromFloat(@mod(n, count));
}

export fn landscape_render(raw: *ct.CT, values: ct.Value, movie: bool) ct.Value {
    const c = ct.Call{ .raw = raw };
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    if (w == 0 or h == 0 or w > std.math.maxInt(usize) / 4 / h) return c.fail("观察尺寸无效");
    const output = c.buffer(w * h * 4) orelse return c.fail("观察缓冲区分配失败");
    const id: u64 = @intFromFloat(c.number(values, "result"));
    if (id == 0) return output.value;

    // Uncommitted changes to the generator settings never alter the accepted film.
    const file = c.asset(id) orelse return c.fail("未找到已采纳素材");
    const bytes = c.data(file) orelse return c.fail("无法读取已采纳素材");
    const film = Film.parse(bytes, movie) orelse return c.fail(if (movie) "请选择山水生成的 AVI 视频" else "请选择山水生成的 BMP 图像");
    film.sample(bytes, frameIndex(c, values, film), output.bytes, w, h);
    return output.value;
}
