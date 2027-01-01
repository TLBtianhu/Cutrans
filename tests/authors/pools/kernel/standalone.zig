const std = @import("std");
const Field = @import("field.zig").Field;

extern "c" fn clock_gettime_nsec_np(clock_id: c_uint) u64;
fn now() u64 {
    return clock_gettime_nsec_np(4); // macOS CLOCK_MONOTONIC_RAW
}

pub fn main() !void {
    const allocator = std.heap.c_allocator;
    const sites = [_][2]u8{ .{ 0, 0 }, .{ 113, 201 }, .{ 255, 35 }, .{ 137, 128 } };
    for ([_]u32{ 202607, 913 }) |seed| {
        for (0..11) |trial| {
            const before = now();
            const field = try Field.init(allocator, seed);
            defer field.deinit(allocator);
            const first = field.sample(0, 0);
            const cold_ns = now() - before;
            var total: u64 = 0;
            var samples: [sites.len]u32 = undefined;
            for (sites, &samples) |site, *slot| slot.* = field.sample(site[0], site[1]);
            const hot = now();
            for (0..1024) |j| {
                const site = sites[j % sites.len];
                total += field.sample(site[0], site[1]);
            }
            const warm_ns = now() - hot;
            std.debug.print("{d} {d} {d} {d} {d} {d} {d} {d} {d} {d}\n", .{
                seed, trial, cold_ns, warm_ns, first, samples[0], samples[1], samples[2], samples[3], total,
            });
        }
    }
}
