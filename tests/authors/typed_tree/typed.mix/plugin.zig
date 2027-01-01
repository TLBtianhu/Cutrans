const ct = @import("cutrans");
const api = @import("api");
const local = @import("local");

comptime {
    api.Mix.implement(&mix);
}

fn mix(raw: *ct.CT, x: u32, out: ct.Value) callconv(.c) u32 {
    const c = ct.Call{ .raw = raw };
    const factor = local.read(c, out, "factor", "mixDigest") orelse return api.failed;
    const bias = api.Bias.linked(c) orelse return api.failed;
    if (!c.putNumber(out, "mixPhase", c.number(c.request(), "phase"))) return api.failed;
    return bias.invoke(.{ x *% factor, out });
}
