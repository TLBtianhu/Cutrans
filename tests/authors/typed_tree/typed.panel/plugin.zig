const ct = @import("cutrans");
const api = @import("api");
const local = @import("local");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    const offset = local.read(c, out, "offset", "panelDigest") orelse return c.fail("panel weight");
    const x: u32 = @intFromFloat(c.number(values, "input"));
    const phase: u32 = @intFromFloat(c.number(c.request(), "phase"));
    const mix = api.Mix.dynamic(c) orelse return c.fail("typed.mix unavailable");
    const result = mix.invoke(.{ x + offset + phase, out });
    if (result == api.failed) return c.fail("typed.mix evaluation failed");
    if (!c.putNumber(out, "answer", @floatFromInt(result))) return null;
    return out;
}
