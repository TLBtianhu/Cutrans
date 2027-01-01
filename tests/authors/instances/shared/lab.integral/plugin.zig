// 3072 × 3072, unsigned 8-bit rings. The release test builds a second
// provider with a different phase bias, keeping both call signatures intact.
const bias: u32 = 0;
const side = 3072;
const stride = side + 1;

fn luma(x: u32, y: u32, phase: u32) u32 {
    const dx = x -% (side / 2 + 128);
    const dy = y -% (side / 2 + 64);
    const radius2 = dx *% dx + dy *% dy;
    return ((radius2 >> 5) + phase + bias) & 255;
}

// Row/column zero are sentinels. 3072² × 255 fits in u32.
export fn integral_build(table: [*]u32, phase: u32) void {
    @memset(table[0..stride], 0);
    for (0..side) |y| {
        const row = (y + 1) * stride;
        table[row] = 0;
        var line: u32 = 0;
        for (0..side) |x| {
            line += luma(@intCast(x), @intCast(y), phase);
            table[row + x + 1] = table[row + x + 1 - stride] + line;
        }
    }
}

// The allocation-free fallback only evaluates the requested rectangle.
export fn integral_direct(phase: u32, x: u32, y: u32, w: u32, h: u32) u32 {
    var sum: u32 = 0;
    for (y..y + h) |j| {
        for (x..x + w) |i| sum += luma(@intCast(i), @intCast(j), phase);
    }
    return sum;
}
