// Periodic scalar field. All units are unsigned 16-bit sensor counts.
// The cached map is immutable after initialization, so callers can sample in parallel.
const std = @import("std");
const Allocator = std.mem.Allocator;

pub const side = 256;
const Map = [side * side]u16;

pub const Field = struct {
    map: *Map,

    pub fn init(allocator: Allocator, seed: u32) !Field {
        const map = try allocator.create(Map);
        errdefer allocator.destroy(map);
        const work = try allocator.create(Map);
        defer allocator.destroy(work);
        var s = seed;
        for (map) |*pixel| {
            s = s *% 1664525 +% 1013904223;
            pixel.* = @intCast(s >> 16);
        }
        // Two steps per pass keep the final map in its allocated position.
        for (0..16) |_| {
            diffuse(map, work);
            diffuse(work, map);
        }
        return .{ .map = map };
    }

    pub fn deinit(self: Field, allocator: Allocator) void {
        allocator.destroy(self.map);
    }

    // Sum a 65x65 window about the requested site. Both edges wrap.
    pub fn sample(self: Field, x: u8, y: u8) u32 {
        var value: u32 = 0;
        for (0..65) |row| {
            const j = (y -% 32) +% @as(u8, @intCast(row));
            for (0..65) |col| {
                const i = (x -% 32) +% @as(u8, @intCast(col));
                value += self.map[@as(usize, j) * side + i];
            }
        }
        return value;
    }
};

fn diffuse(input: *const Map, output: *Map) void {
    for (0..side) |y| {
        const base = y * side;
        const above = ((y + side - 1) % side) * side;
        const below = ((y + 1) % side) * side;
        for (0..side) |x| {
            const center: u32 = input[base + x];
            const sum = center * 4 + input[above + x] + input[below + x] +
                input[base + ((x + side - 1) % side)] + input[base + ((x + 1) % side)];
            output[base + x] = @intCast((sum + 4) >> 3);
        }
    }
}
