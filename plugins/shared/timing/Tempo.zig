//! Local quarter notes and seconds. Both directions use the same anchors.
const std = @import("std");
const ct = @import("cutrans");

pub const Segment = struct {
    beat: f64,
    second: f64,
    bpm: f64,

    pub fn seconds(s: Segment, beat: f64) f64 {
        return s.second + (beat - s.beat) * (60 / s.bpm);
    }

    pub fn beats(s: Segment, second: f64) f64 {
        return s.beat + (second - s.second) / (60 / s.bpm);
    }
};

pub const Clock = struct {
    segments: []const Segment,

    pub fn read(a: std.mem.Allocator, raw: *ct.CT, values: ct.Value) !Clock {
        const c: ct.Call = .{ .raw = raw };
        const rows = c.get(values, "tempos");
        const bpm = c.number(values, "bpm");
        if (!(bpm > 0) or c.kind(rows) != ct.abi.CT_ARRAY) return error.InvalidTempo;
        const map = try a.alloc(Segment, c.count(rows) + 1);
        errdefer a.free(map);
        map[0] = .{ .beat = 0, .second = 0, .bpm = bpm };
        for (map[1..], 0..) |*next, i| {
            const row = c.at(rows, i);
            const beat = c.number(row, "beat");
            const speed = c.number(row, "bpm");
            if (!(beat > map[i].beat and speed > 0)) return error.InvalidTempo;
            next.* = .{ .beat = beat, .second = map[i].seconds(beat), .bpm = speed };
        }
        return .{ .segments = map };
    }

    pub fn deinit(k: Clock, a: std.mem.Allocator) void {
        a.free(k.segments);
    }

    fn segment(k: Clock, comptime field: []const u8, value: f64) Segment {
        var lo: usize = 0;
        var hi = k.segments.len;
        while (lo + 1 < hi) {
            const mid = lo + (hi - lo) / 2;
            if (@field(k.segments[mid], field) <= value) lo = mid else hi = mid;
        }
        return k.segments[lo];
    }

    pub fn atTime(k: Clock, second: f64) Segment {
        return k.segment("second", second);
    }

    pub fn seconds(k: Clock, beat: f64) f64 {
        return k.segment("beat", beat).seconds(beat);
    }

    pub fn beats(k: Clock, second: f64) f64 {
        return k.atTime(second).beats(second);
    }

    /// The public range is in seconds. Derive the beat grid from both endpoints
    /// so a tempo change within this viewport cannot shift the right edge.
    pub fn visible(k: Clock, c: ct.Call, settings: ct.Value) struct { first: f64, span: f64 } {
        const range = ct.Canvas.TimeRange.read(c, c.get(settings, "range"));
        const first = k.beats(range.first);
        return .{ .first = first, .span = k.beats(range.first + range.span) - first };
    }
};

/// Skip subdivisions before scanning when they would overlap on screen.
/// Return a multiple of the bar length for the broadest overviews.
pub fn tickStride(unit: f64, grid: f64) f64 {
    if (unit / grid >= 5) return 1;
    if (unit >= 5) return grid;
    return 4 * grid * @max(1, @ceil(5 / (4 * unit)));
}
