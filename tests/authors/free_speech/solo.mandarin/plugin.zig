const ct = @import("cutrans");
const voice = @import("voice.zig");

const Speech = ct.Function("ct.speech.synthesis", "ct_synthesize", fn (*ct.CT, ct.Value, ct.Value) callconv(.c) ct.Value);

comptime {
    Speech.implement(&speak);
}

fn speak(raw: *ct.CT, request: ct.Value, options: ct.Value) callconv(.c) ct.Value {
    const call = ct.Call{ .raw = raw };
    const text = call.slice(call.get(request, "text")) orelse return call.fail("缺少台词");
    const quick = call.matches(options, "pace", "quick");
    var line: voice.Line = .{};
    line.parse(text, quick) catch |err| return call.fail(switch (err) {
        error.Unknown => "小词表普通话遇到未收录的字，可试“你好，妈妈爱我”",
        error.Empty => "小词表普通话需要至少一个汉字",
        error.TooLong => "小词表普通话每句最多 1000 字",
    });
    const begin = call.number(request, "from");
    const end = call.number(request, "to");
    const result = call.object() orelse return null;
    const output = call.buffer(line.frames * 2) orelse return null;
    var pos: usize = 0;
    for (line.units[0..line.len]) |unit| {
        const fraction = @as(f64, @floatFromInt(pos)) / @as(f64, @floatFromInt(output.bytes.len));
        if (call.cancelled() or !call.progress(begin + fraction * (end - begin), "合成普通话")) return null;
        const next = pos + unit.frames * 2;
        unit.render(output.bytes[pos..next]);
        pos = next;
    }
    if (!call.progress(end, "普通话合成完成")) return null;
    call.put(result, "pcm", output.value);
    if (!call.putNumber(result, "rate", voice.rate) or
        !call.putText(result, "recipe", if (quick) "solo.mandarin/v1 zh 24000Hz pace=quick" else "solo.mandarin/v1 zh 24000Hz pace=normal")) return null;
    return result;
}
