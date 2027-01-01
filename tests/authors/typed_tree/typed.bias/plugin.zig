const ct = @import("cutrans");
const api = @import("api");
const local = @import("local");

comptime {
    api.Bias.implement(&bias);
}

// 保留一个可独立反汇编的入口，检查联合编译后曲线是否内联。
export fn typed_fold(x: u32, offset: u32) u32 {
    return api.Curve.pure(.{x}) +% offset;
}

fn bias(raw: *ct.CT, x: u32, out: ct.Value) callconv(.c) u32 {
    const c = ct.Call{ .raw = raw };
    const add = local.read(c, out, "bias", "biasDigest") orelse return api.failed;
    const curve = api.Curve.dynamic(c) orelse return api.failed;
    const value = curve.invoke(.{x});
    const result = typed_fold(x, add);
    if (result != value +% add) return api.failed;
    if (!c.putNumber(out, "dynamicCurve", @floatFromInt(value))) return api.failed;
    if (!c.putNumber(out, "biasPhase", c.number(c.request(), "phase"))) return api.failed;
    return result;
}
