//! Own only the local memory of the selected interpreter. One aligned
//! allocation contains, in order, its private state, its variable number of
//! filter sections, the effect delay and the compensation delay. The budget
//! query and the allocator use the same layout. Audio never grows a slice.
const std = @import("std");
const d = @import("core.zig");
const book = @import("catalog.zig");
const Id = book.Id;
const P = d.Pair;

pub const Body = union(enum) {
    simple,
    shape: *@import("oversample.zig").Bank,
    ceiling: *@import("dynamics.zig").Ceiling,
    dynamics: *@import("dynamics.zig").State,
    bands: *@import("contour.zig").State,
    meter: *@import("../loudness.zig").Meter,
    clean: *@import("spectral.zig").Clean,
    near: *@import("near.zig").State,
    formant: *@import("formant.zig").State,
    silk: *@import("silk.zig").State,
    carve: *@import("carve.zig").State,
    match: *@import("align.zig").State,
    pitch: *@import("pitch.zig").Tracker,
    room: *@import("space.zig").Room,
    plate: *@import("plate.zig").Plate,
    phaser: *[8]P,
    hum: *@import("repair.zig").Hum,
    plosive: *@import("repair.zig").Plosive,
    prism: *@import("repair.zig").Prism,

    const Tag = std.meta.Tag(Body);
    fn tag(id: Id) Tag {
        return switch (id) {
            .rack => .simple,
            .drive, .clip, .harmonics => .shape,
            .compressor, .dynamic, .gate, .ducker, .deess, .multiband, .punch, .rider => .dynamics,
            .limiter => .ceiling,
            .cleanup => .clean,
            .carve => .carve,
            .near => .near,
            .formant => .formant,
            .silk => .silk,
            .@"align" => .match,
            .contour => .bands,
            .meter => .meter,
            .pitch => .pitch,
            .room => .room,
            .plate => .plate,
            .phaser => .phaser,
            .hum => .hum,
            .plosive => .plosive,
            .prism => .prism,
            .impulse, .utility, .echo, .chorus, .doubler, .equalizer, .field, .motion => .simple,
        };
    }
    fn State(comptime key: Tag) type {
        const T = @typeInfo(@FieldType(Body, @tagName(key))).pointer.child;
        if (@alignOf(T) > @alignOf(P)) @compileError("DSP slab alignment too small");
        return T;
    }
    fn size(comptime id: Id) usize {
        return switch (tag(id)) {
            .simple => 0,
            inline else => |key| words(State(key)),
        };
    }
    pub fn bind(comptime id: Id, sr: f64, area: []P) Body {
        std.debug.assert(area.len == size(id));
        switch (tag(id)) {
            .simple => return .simple,
            inline else => |key| {
                const ptr: *State(key) = @ptrCast(area.ptr);
                ptr.* = switch (key) {
                    .phaser => @splat(d.zero),
                    .meter => State(key).init(sr),
                    else => .{},
                };
                return @unionInit(Body, @tagName(key), ptr);
            },
        }
    }
};
fn words(comptime T: type) usize {
    return (@sizeOf(T) + @sizeOf(P) - 1) / @sizeOf(P);
}
fn sections(id: Id) usize {
    return switch (id) {
        .utility, .field => 1,
        .echo, .harmonics, .impulse => 2,
        .drive => 3,
        .equalizer => 10,
        else => 0,
    };
}
fn duration(id: Id) f64 {
    return switch (id) {
        .room => 0.62,
        .echo => 5.61,
        .impulse => 0.25,
        .chorus => 0.08,
        .doubler => 0.23,
        .utility => 0.043,
        .pitch => 0.08,
        else => 0,
    };
}
pub const Layout = struct {
    state: usize,
    filters: usize,
    delay: usize,
    pdc: usize,

    pub fn init(comptime id: Id, sr: f64) Layout {
        const t = duration(id);
        return .{
            .state = Body.size(id),
            .filters = sections(id),
            .delay = switch (id) {
                .plosive => @import("repair.zig").Plosive.count(sr),
                .plate => @import("plate.zig").Plate.count(sr),
                .@"align" => @import("align.zig").count(sr),
                .prism => @import("repair.zig").Prism.count(sr),
                else => if (t > 0) d.index(@ceil(sr * t)) + 48 else 0,
            },
            .pdc = book.spec(id).samples(sr),
        };
    }
    fn endFilters(l: Layout) usize {
        return l.state + words(d.Filter) * l.filters;
    }
    pub fn count(l: Layout) usize {
        return l.endFilters() + l.delay + l.pdc;
    }
    pub fn prepare(l: Layout, comptime id: Id, s: anytype) void {
        const mem = s.buf;
        std.debug.assert(mem.len == l.count());
        s.body = Body.bind(id, s.sr, mem[0..l.state]);
        const start = l.endFilters();
        if (l.filters > 0) {
            const p: [*]d.Filter = @ptrCast(mem[l.state..start].ptr);
            s.f = p[0..l.filters];
            @memset(s.f, .{});
        }
        const delay = mem[start..][0..l.delay];
        switch (s.body) {
            inline .room, .plosive, .prism, .plate, .match => |r| r.init(delay, s.sr),
            else => if (delay.len != 0) s.delay.bind(delay),
        }
        if (l.pdc != 0) s.delayed.bind(mem[start + l.delay ..]);
    }
};
