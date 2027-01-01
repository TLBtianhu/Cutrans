const ct = @import("cutrans");

// 计算第 y 行 1024 个亮度值的总和，失败时返回 0（有效行总和始终非零）。
pub const Luma = ct.Function("lab.sampling", "lab_luma", fn (*ct.CT, u32) callconv(.c) u32);
