//! The diagnostic ASR only marks the non-silent interval.
const ct = @import("cutrans");
const S = ct.String;

export fn ct_speech_lines(raw: *ct.CT, pcm: [*]const f32, frames: usize, start: f64, _: S, _: c_int, _: c_int, _: c_int, _: ct.Value, _: f64, _: f64) ct.Value {
    const c = ct.Call{ .raw = raw };
    var first: usize = 0;
    var last = frames;
    while (first < last and @abs(pcm[first]) < 0.01) first += 1;
    while (last > first and @abs(pcm[last - 1]) < 0.01) last -= 1;
    const result = c.array() orelse return null;
    if (first == last) return result;
    const item = c.object() orelse return null;
    if (!c.putText(item, "text", "CPU probe") or
        !c.putNumber(item, "start", start + @as(f64, @floatFromInt(first)) / 48000) or
        !c.putNumber(item, "end", start + @as(f64, @floatFromInt(last)) / 48000)) return null;
    c.append(result, item);
    return result;
}
