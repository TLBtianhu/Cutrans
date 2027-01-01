const std = @import("std");
const ct = @import("cutrans");
const L = ct.Layers;

// The replay harness opens these gates after sampling the runtime. No
// environment variables are needed for ordinary rendering.
extern "c" fn getenv(name: ct.String) ?ct.String;
extern "c" fn access(path: ct.String, mode: c_int) c_int;
extern "c" fn write(fd: c_int, msg: [*]const u8, n: usize) isize;
extern "c" fn usleep(micros: c_uint) c_int;

fn gate(c: ct.Call, comptime name: [:0]const u8) !void {
    const path = getenv(name) orelse return;
    if (access(path, 0) == 0) return;
    const marker = name ++ "\n";
    _ = write(2, marker.ptr, marker.len);
    for (0..1200) |_| {
        if (access(path, 0) == 0) return;
        if (c.cancelled()) return error.Cancelled;
        _ = usleep(10000);
    }
    return error.Timeout;
}

const Plane = struct {
    pixels: []u8,
    memory: *ct.Memory,

    pub fn init(m: *ct.Memory, area: ct.Region) !Plane {
        const pixels = try m.allocator().alloc(u8, area.byteCount());
        for (0..L.pixelCount(area)) |i| {
            const xy = point(area, i);
            pixels[i * 4 ..][0..4].* = .{
                @truncate(3 * xy.x + xy.y + 17),
                @truncate(xy.x + 2 * xy.y + 29),
                @truncate(xy.x ^ xy.y ^ 197),
                255,
            };
        }
        return .{ .pixels = pixels, .memory = m };
    }

    pub fn deinit(self: *Plane, m: *ct.Memory) void {
        m.give(self.pixels.ptr);
    }

    fn reader(self: Plane) !Reader {
        return .{
            .data = self.pixels,
            .ref = self.memory.hold(self.pixels.ptr) orelse return error.OutOfMemory,
        };
    }
};

const Reader = struct {
    data: []const u8,
    ref: ?*ct.Storage,

    fn close(self: *Reader) void {
        if (self.ref) |ref| ref.drop();
        self.ref = null;
        self.data = &.{};
    }
};

fn point(area: ct.Region, i: usize) struct { x: usize, y: usize } {
    const width: usize = @intCast(area.width);
    return .{
        .x = @as(usize, @intCast(area.x)) + i % width,
        .y = @as(usize, @intCast(area.y)) + i / width,
    };
}

const Readers = struct {
    first: Reader,
    second: Reader,
    copy: ?Reader,

    fn open(c: ct.Call, src: Plane, echo: Plane, need_copy: bool) !Readers {
        var first = try src.reader();
        errdefer first.close();
        var second = try echo.reader();
        errdefer second.close();

        var copy: ?Reader = null;
        if (need_copy) {
            const m = c.memory();
            const bytes = try c.allocator().dupe(u8, src.pixels);
            defer m.give(bytes.ptr);
            for (bytes, 0..) |*b, i| {
                if (i % 4 != 3) b.* = ~b.*;
            }
            try gate(c, "PRISM_BORROWED");
            copy = try (Plane{ .pixels = bytes, .memory = m }).reader();
        }
        return .{ .first = first, .second = second, .copy = copy };
    }

    fn close(self: *Readers) void {
        self.first.close();
        self.second.close();
        if (self.copy) |*copy| copy.close();
    }
};

fn prepare(c: ct.Call, area: ct.Region, need_copy: bool) !Readers {
    const Pool = ct.Pool(Plane, ct.Region);
    const key: ct.Instance = .{ .kind = "prism/rgba8/1", .key = std.mem.asBytes(&area) };
    if (Pool.borrow(c, key, area)) |a| {
        defer a.release();
        if (Pool.borrow(c, key, area)) |b| {
            defer b.release();
            if (a.item != b.item) return error.SharedPlaneMismatch;
            return Readers.open(c, a.item.*, b.item.*, need_copy);
        }
        if (c.cancelled()) return error.Cancelled;
        return Readers.open(c, a.item.*, a.item.*, need_copy);
    }
    if (c.cancelled()) return error.Cancelled;
    var local = try Plane.init(c.memory(), area);
    defer local.deinit(c.memory());
    return Readers.open(c, local, local, need_copy);
}

fn facet(c: ct.Call, rows: ct.Value, item: ct.Value) !usize {
    const key = c.text(c.get(item, "$id")) orelse return error.MissingLayer;
    const row = c.byKey(rows, key) orelse return error.MissingLayer;
    return if (c.matches(row, "facet", "negative")) 2 else if (c.matches(row, "facet", "echo")) 1 else 0;
}

fn render(c: ct.Call, values: ct.Value) !ct.Value {
    const rows = c.get(values, "layers");
    const p = L.select(c, "/layers", rows, c.request()) orelse return null;
    const layers = c.get(p, "layers");
    const count = c.count(layers);
    if (count == 0 or L.styleOnly(c, c.request())) return p;
    const area = ct.Region.parse(c, p) orelse return error.InvalidRegion;
    var needed: [3]bool = @splat(false);
    for (0..count) |i| needed[try facet(c, rows, c.at(layers, i))] = true;

    var readers = try prepare(c, area, needed[2]);
    defer readers.close();
    try gate(c, "PRISM_RETURNED");
    var original: ?ct.Buffer = null;
    if (needed[0] or needed[1]) {
        original = c.buffer(area.byteCount()) orelse return error.OutOfMemory;
        @memcpy(original.?.bytes, readers.first.data);
    }
    readers.first.close();
    try gate(c, "PRISM_ONE_LEFT");
    if (original) |src| {
        if (!std.mem.eql(u8, src.bytes, readers.second.data)) return error.AliasChanged;
    }
    readers.second.close();
    try gate(c, "PRISM_COPY_ONLY");

    var negative: ?ct.Buffer = null;
    if (readers.copy) |*copy| {
        negative = c.buffer(area.byteCount()) orelse return error.OutOfMemory;
        @memcpy(negative.?.bytes, copy.data);
        copy.close();
    }
    var masks: [3]ct.Value = @splat(null);
    for (0..count) |i| {
        const row = c.at(layers, i);
        const index = try facet(c, rows, row);
        if (masks[index] == null) {
            const mask = c.buffer(L.pixelCount(area)) orelse return error.OutOfMemory;
            for (mask.bytes, 0..) |*b, j| {
                const xy = point(area, j);
                const tile = (xy.x / 32 + 2 * (xy.y / 32)) % 3;
                b.* = if (tile == index) 255 else 0;
            }
            masks[index] = mask.value;
        }
        c.put(row, "mask", masks[index]);
        c.put(row, "pixels", if (index == 2) negative.?.value else original.?.value);
    }
    try gate(c, "PRISM_PUBLISHED");
    return p;
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    return render(c, values) catch |err| c.fail(@errorName(err));
}

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    return L.picture(.{ .raw = raw }, projection);
}
