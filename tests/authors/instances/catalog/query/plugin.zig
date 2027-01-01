// Each input byte is one observation. Count ordered adjacent state pairs.
const ct = @import("cutrans");
const std = @import("std");

extern fn fopen(name: ct.String, mode: ct.String) ?*anyopaque;
extern fn fread(bytes: [*]u8, size: usize, count: usize, file: *anyopaque) usize;
extern fn ferror(file: *anyopaque) c_int;
extern fn fclose(file: *anyopaque) c_int;

const Counters = [256][256]u16;
const Codes = [256]u8;
const Input = struct {
    samples: []const u8,
    path: ct.String,
    call: ct.Call,

    fn codes(input: Input) ?Codes {
        const file = fopen(input.path, "rb") orelse return null;
        defer _ = fclose(file);
        var data: [257]u8 = undefined;
        if (fread(&data, 1, data.len, file) != 256 or ferror(file) != 0) return null;
        return data[0..256].*;
    }

    // A single popular transition can exceed the compact index. Count it
    // exactly without allocating an alternative table on that path.
    fn count(input: Input, source: u8, target: u8) ?usize {
        const map = input.codes() orelse return null;
        var total: usize = 0;
        for (1..input.samples.len) |i| {
            if (i % 65536 == 0 and input.call.cancelled()) return null;
            if (map[input.samples[i - 1]] == source and map[input.samples[i]] == target) total += 1;
        }
        return total;
    }
};

// The public pool allocates the Table itself. Its counters are separate,
// so construction failure exercises both the provider and pool cleanups.
const Table = struct {
    counts: *Counters,

    pub fn init(memory: *ct.Memory, input: Input) !Table {
        const map = input.codes() orelse return error.InvalidCodebook;
        const allocator = memory.allocator();
        const counts = try allocator.create(Counters);
        errdefer allocator.destroy(counts);
        @memset(std.mem.asBytes(counts), 0);
        for (1..input.samples.len) |i| {
            const counter = &counts[map[input.samples[i - 1]]][map[input.samples[i]]];
            if (counter.* == std.math.maxInt(u16)) return error.CounterOverflow;
            if (i % 65536 == 0 and input.call.cancelled()) return error.Cancelled;
            counter.* += 1;
        }
        return .{ .counts = counts };
    }

    pub fn deinit(table: *Table, memory: *ct.Memory) void {
        memory.allocator().destroy(table.counts);
    }
};

fn query(c: ct.Call, asset: u64, station: ct.String, source: u8, target: u8) ?usize {
    const asset_hash = c.assetDigest(asset) orelse return null;
    const package_hash = c.fileDigest(station, "codes.bin") orelse return null;
    const input = Input{
        .samples = c.data(c.asset(asset)) orelse return null,
        .path = c.file(station, "codes.bin") orelse return null,
        .call = c,
    };
    if (input.samples.len < 2) return 0;

    // Two fixed 64-byte hex digests and one final variable-length identity.
    // The relative resource path is constant for this kind.
    var storage: [4096]u8 = undefined;
    const key = std.fmt.bufPrint(&storage, "{s}{s}{s}", .{ asset_hash, package_hash, station }) catch return null;
    const table = ct.Pool(Table, Input).borrow(c, .{
        .kind = "field.pairs/codes.bin/2",
        .key = key,
    }, input) orelse {
        if (c.cancelled()) return null;
        return input.count(source, target);
    };
    defer table.release();
    return table.item.counts[source][target];
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const station = c.text(c.get(values, "station")) orelse return null;
    const asset: u64 = @intFromFloat(c.number(values, "samples"));
    const source: u8 = @intFromFloat(c.number(c.request(), "source"));
    const target: u8 = @intFromFloat(c.number(c.request(), "target"));
    const ready = asset != 0 and station[0] != 0;
    const result = c.object() orelse return null;
    if (!c.putBool(result, "ready", ready)) return null;
    if (ready) {
        const count = query(c, asset, station, source, target) orelse {
            if (c.cancelled()) return null;
            return c.fail("请检查观测序列与测站附件 codes.bin（恰好 256 字节）");
        };
        if (!c.putNumber(result, "count", @floatFromInt(count))) return null;
    }
    return result;
}
