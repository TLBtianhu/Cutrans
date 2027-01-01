const ct = @import("cutrans");
const V = ct.Value;
const a = ct.audio;
const editor = @import("Editor.zig");
const mix = @import("track_audio");

export fn ct_draw(raw: *ct.CT, values: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const w = a.window(c, c.request()) orelse return c.fail("试听取样时间或长度无效");
    const rows = c.get(values, "tracks");
    const audio = if (c.number(view, "solo") != 0) blk: {
        // Only this view listens in solo. It does not alter the projection.
        if (c.byKey(rows, c.text(c.get(view, "track")) orelse "")) |row| break :blk mix.trackAudio(c, row, w);
        const silence = c.buffer(a.size(w.frames, 2)) orelse return c.fail("无法分配立体声缓冲");
        break :blk a.value(c, silence.value, 2, 0);
    } else mix.play(c, c.preview() orelse return c.fail("读取分轨试听失败"));
    if (c.matches(c.request(), "signal", "audio")) return audio;
    const samples = a.read(c, audio, w) orelse return c.fail("需要立体声试听音频");
    if (samples.channels != 2) return c.fail("需要立体声试听音频");
    const image = editor.image(c, rows, view, samples) orelse return c.fail("无法创建分轨编辑画面");
    const result = c.object() orelse return c.fail("无法创建分轨编辑画面");
    c.put(result, "image", image);
    c.put(result, "audio", audio);
    return result;
}

export fn ct_interact(raw: *ct.CT, values: V, view: V, event: V, gesture: V) V {
    return editor.interact(.{ .raw = raw }, values, view, event, gesture);
}
