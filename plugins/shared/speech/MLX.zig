//! Public lifetime of an MLX allocator ticket. Keep the ticket until every
//! dependent operation has released its resources, then release it once.
const ct = @import("cutrans");

pub const Borrow = ct.Function("ct.mlx", "ct_mlx_borrow", fn (*ct.CT) callconv(.c) ?*anyopaque);
pub const Release = ct.Function("ct.mlx", "ct_mlx_release", fn (*ct.CT, *anyopaque) callconv(.c) void);
