//! A diagnostic synthesizer. Only the second line returns a broken result.
//! A failed batch must leave both original takes and the revision untouched.
const std = @import("std");
const ct = @import("cutrans");

export fn ct_synthesize(raw: *ct.CT, request: ct.Value, options: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const first = c.number(request, "from") == 0;
    const mode = if (first) "" else c.slice(c.get(options, "failure")) orelse "";
    if (std.mem.eql(u8, mode, "type")) return c.num(1);
    const out = c.object() orelse return null;
    const buffer = c.buffer(if (std.mem.eql(u8, mode, "pcm")) 3 else 4) orelse return null;
    @memset(buffer.bytes, 1);
    c.put(out, "pcm", buffer.value);
    if (!c.putNumber(out, "rate", if (std.mem.eql(u8, mode, "rate")) 11025.5 else 16000)) return null;
    if (!c.putText(out, "recipe", if (std.mem.eql(u8, mode, "recipe")) "" else "diagnostic")) return null;
    return out;
}
