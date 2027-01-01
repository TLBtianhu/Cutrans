const ct = @import("cutrans");

// 跨包只传输入和本次输出对象。调用者不传 CT。
const Stage = fn (*ct.CT, u32, ct.Value) callconv(.c) u32;
pub const Mix = ct.Function("typed.mix", "typed_mix", Stage);
pub const Bias = ct.Function("typed.bias", "typed_bias", Stage);
pub const Curve = ct.Function("typed.kernel", "typed_curve", fn (u32) callconv(.c) u32);
pub const failed = ~@as(u32, 0);
