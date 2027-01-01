// Only the probe links this native entry. Never packaged in the plugin.
const voice = @import("solo.mandarin/voice.zig");

export fn reference(text: [*]const u8, len: usize, quick: u8, dst: [*]u8, capacity: usize) usize {
    var line: voice.Line = .{};
    line.parse(text[0..len], quick != 0) catch return 0;
    if (line.frames * 2 > capacity) return 0;
    var pos: usize = 0;
    for (line.units[0..line.len]) |unit| {
        const next = pos + unit.frames * 2;
        unit.render(dst[pos..next]);
        pos = next;
    }
    return pos;
}
