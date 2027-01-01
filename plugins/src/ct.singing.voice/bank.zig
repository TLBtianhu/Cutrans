//! Immutable local sample index. No absolute path or pointer is serialized.
//! Offsets are little-endian and local to this asset. A newly opened Cut
//! only holds a resource handle. PCM, cycle marks and aliases stay shared.
const std = @import("std");
const sig = @import("signals.zig");
const S = []const u8;
pub const magic = "CTVBNK01";
pub const Header = extern struct {
    signature: [8]u8 = magic.*,
    size: u32,
    count: u32,
    directory: u32,
    files: u32,
    mark_count: u32,
    reserved: u32 = 0,
};
pub const Mark = extern struct {
    center: f32,
    period: f32,
    voiced: f32,
    rms: f32,
};
pub const Row = extern struct {
    alias: u32,
    len: u32,
    pcm: u32,
    frames: u32,
    marks: u32,
    pulses: u32,
    rate: u32,
    typical: f32,
    // All five positions refer to the original recording, in samples.
    begin: f32,
    fixed: f32,
    end: f32,
    anchor: f32,
    overlap: f32,
    level: f32,
    reserved: [2]u32 = .{ 0, 0 },
};
comptime {
    if (@sizeOf(Header) != 32 or @sizeOf(Row) != 64 or @sizeOf(Mark) != 16) @compileError("unexpected bank alignment");
}
fn view(comptime T: type, raw: S, offset: usize, n: usize) ?[]align(1) const T {
    const len = n * @sizeOf(T);
    if (offset > raw.len or len > raw.len - offset) return null;
    const data: [*]align(1) const T = @ptrCast(raw[offset..].ptr);
    return data[0..n];
}
pub const Voice = struct {
    alias: S,
    row: Row,
    samples: []align(1) const i16,
    marks: []align(1) const Mark,
    pub fn value(v: *const Voice, i: usize) f32 {
        return @as(f32, @floatFromInt(v.samples[i])) * (1.0 / 32768.0);
    }
    pub fn at(v: *const Voice, x: f32) f32 {
        if (!(x >= 1 and x < sig.f(v.samples.len - 2))) return 0;
        const i: usize = @intFromFloat(x);
        const t = x - sig.f(i);
        const a = v.value(i - 1);
        const b = v.value(i);
        const c = v.value(i + 1);
        const e = v.value(i + 2);
        return b + 0.5 * t * (c - a + t * (2 * a - 5 * b + 4 * c - e + t * (3 * (b - c) + e - a)));
    }
    /// The two adjacent cycles are used to interpolate timbre. No search
    /// over source samples or pitch estimation is needed on the audio thread.
    pub fn preceding(v: *const Voice, x: f32) usize {
        var l: usize = 0;
        var r: usize = v.marks.len - 1;
        while (l + 1 < r) {
            const m = (l + r) / 2;
            if (v.marks[m].center <= x) l = m else r = m;
        }
        return l;
    }
};
pub const Bank = struct {
    raw: S,
    rows: []align(1) const Row,
    header: Header,
    pub fn open(raw: S) ?Bank {
        if (raw.len < @sizeOf(Header)) return null;
        const h = (view(Header, raw, 0, 1) orelse return null)[0];
        if (!std.mem.eql(u8, &h.signature, magic) or h.count == 0 or h.count > 250000 or h.size != raw.len or h.directory < 32) return null;
        const dir = view(Row, raw, h.directory, h.count) orelse return null;
        return .{ .raw = raw, .rows = dir, .header = h };
    }
    pub fn name(b: *const Bank, r: Row) ?S {
        return view(u8, b.raw, r.alias, r.len);
    }
    pub fn voice(b: *const Bank, r: Row) ?Voice {
        if (r.frames < 8 or r.pulses < 2 or r.rate < 16000 or r.rate > 192000 or !(r.typical > 40 and r.typical < 1800) or
            !(r.begin >= -sig.f(r.rate) and r.anchor >= r.begin and r.anchor < r.end and r.fixed >= r.begin and r.end <= sig.f(r.frames) and r.overlap >= -sig.f(r.rate) and r.level >= 0 and r.level <= 1)) return null;
        return .{ .alias = b.name(r) orelse return null, .samples = view(i16, b.raw, r.pcm, r.frames) orelse return null, .marks = view(Mark, b.raw, r.marks, r.pulses) orelse return null, .row = r };
    }
    pub fn find(b: *const Bank, alias: S) ?Voice {
        var lo: usize = 0;
        var hi: usize = b.rows.len;
        while (lo < hi) {
            const mid = (lo + hi) / 2;
            const row = b.rows[mid];
            const text = b.name(row) orelse return null;
            switch (std.mem.order(u8, text, alias)) {
                .lt => lo = mid + 1,
                .gt => hi = mid,
                .eq => return b.voice(row),
            }
        }
        return null;
    }
};
