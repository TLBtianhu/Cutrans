//! 只读固定版本 PyTorch 权重。只按 ZIP 目录定位原始 tensor storage。
//! 不反序列化 data.pkl，不运行模型包中的任何代码。张量编号绑定到下列文件摘要。
const std = @import("std");
const S = []const u8;
pub const Memory = @import("cutrans").Memory;
const File = struct { path: S, size: usize, sha256: S };
pub const Model = enum {
    gpt,
    bert,
    hubert,
    turbo,
    dev,
    vocoder,
    pub fn file(model: Model) File {
        return switch (model) {
            .gpt => .{ .path = "s1v3.ckpt", .size = 155284856, .sha256 = "87133414860ea14ff6620c483a3db5ed07b44be42e2c3fcdad65523a729a745a" },
            .bert => .{ .path = "chinese-roberta-wwm-ext-large/pytorch_model.bin", .size = 651225145, .sha256 = "e53a693acc59ace251d143d068096ae0d7b79e4b1b503fa84c9dcf576448c1d8" },
            .hubert => .{ .path = "chinese-hubert-base/pytorch_model.bin", .size = 188811417, .sha256 = "24164f129c66499d1346e2aa55f183250c223161ec2770c0da3d3b08cf432d3c" },
            .dev => .{ .path = "gsv-v5-pretrained/s2Gv5dev.pth", .size = 766385517, .sha256 = "16c11fc588a9229a479316a11fc0f518087e79773f5271666a90b39d50460407" },
            .turbo => .{ .path = "gsv-v5-pretrained/s2Gv5turbo.pth", .size = 766406144, .sha256 = "287b32a06b7d486f5303ec520468b0728fb01aac8b0f5d86fd5455c9a1d3e022" },
            .vocoder => .{ .path = "gsv-v5-pretrained/vocoder.pth", .size = 57761163, .sha256 = "b7543c83222aa2105bb4efb56845086bc5f2eeba61243d723ffa062052b3221f" },
        };
    }
};
const sys = struct {
    extern "c" fn open([*:0]const u8, c_int, ...) c_int;
    extern "c" fn close(c_int) c_int;
    extern "c" fn lseek(c_int, i64, c_int) i64;
    extern "c" fn mmap(?*anyopaque, usize, c_int, c_int, c_int, i64) [*]const u8;
    extern "c" fn munmap([*]const u8, usize) c_int;
    extern "c" fn CC_SHA256([*]const u8, u32, *[32]u8) [*]u8;
};

pub const Archive = struct {
    mapping: Memory.Ticket,
    bytes: S,
    records: [1024]S = @splat(&.{}),

    pub fn open(memory: *Memory, weights: S, model: Model) !Archive {
        const file = model.file();
        var storage: [4096]u8 = undefined;
        if (std.mem.indexOfScalar(u8, weights, 0) != null) return error.BadSpeechModel;
        const path = try std.fmt.bufPrintSentinel(&storage, "{s}/{s}", .{ weights, file.path }, 0);
        const fd = sys.open(path, 0);
        if (fd < 0) return error.ModelNotReady;
        defer _ = sys.close(fd);
        if (sys.lseek(fd, 0, 2) != file.size) return error.BadSpeechModel;
        const ticket = memory.account(file.size, .known) orelse return error.OutOfMemory;
        const p = sys.mmap(null, file.size, 1, 2, fd, 0);
        if (@intFromPtr(p) == std.math.maxInt(usize)) {
            ticket.release();
            return error.ModelMapping;
        }
        var archive = Archive{ .mapping = ticket, .bytes = p[0..file.size] };
        errdefer archive.close();
        var digest: [32]u8 = undefined;
        _ = sys.CC_SHA256(p, @intCast(file.size), &digest);
        if (!std.mem.eql(u8, &std.fmt.bytesToHex(digest, .lower), file.sha256)) return error.BadSpeechModel;
        try archive.index();
        return archive;
    }
    pub fn close(self: *Archive) void {
        _ = sys.munmap(self.bytes.ptr, self.bytes.len);
        self.mapping.release();
        self.* = undefined;
    }
    fn short(s: S, pos: usize) usize {
        return std.mem.readInt(u16, s[pos..][0..2], .little);
    }
    fn long(s: S, pos: usize) usize {
        return std.mem.readInt(u32, s[pos..][0..4], .little);
    }
    fn index(self: *Archive) !void {
        const data = self.bytes;
        const end = data.len - 22;
        if (long(data, end) != 0x06054b50) return error.BadSpeechModel;
        var pos = long(data, end + 16);
        for (0..short(data, end + 10)) |_| {
            if (pos + 46 > end or long(data, pos) != 0x02014b50 or short(data, pos + 10) != 0) return error.BadSpeechModel;
            const size = long(data, pos + 24);
            const len = short(data, pos + 28);
            const local = long(data, pos + 42);
            if (pos + 46 + len > end or local + 30 > end or long(data, local) != 0x04034b50) return error.BadSpeechModel;
            const name = data[pos + 46 ..][0..len];
            pos += 46 + len + short(data, pos + 30) + short(data, pos + 32);
            const marker = std.mem.find(u8, name, "/data/") orelse continue;
            const id = std.fmt.parseInt(usize, name[marker + 6 ..], 10) catch return error.BadSpeechModel;
            const start = local + 30 + short(data, local + 26) + short(data, local + 28);
            if (id >= self.records.len or self.records[id].len != 0 or start + size > end or start % 2 != 0) return error.BadSpeechModel;
            self.records[id] = data[start..][0..size];
        }
    }
    pub fn half(self: *const Archive, id: usize, elements: usize) ![]const f16 {
        if (id >= self.records.len or elements == 0 or elements > self.bytes.len / 2 or self.records[id].len != elements * 2) return error.BadSpeechTensor;
        return @alignCast(std.mem.bytesAsSlice(f16, self.records[id]));
    }
    pub fn read(self: *const Archive, a: std.mem.Allocator, id: usize, elements: usize) ![]f32 {
        const src = try self.half(id, elements);
        const dst = try a.alloc(f32, elements);
        widen(src, dst);
        return dst;
    }
};
pub fn widen(src: []const f16, dst: []f32) void {
    std.debug.assert(src.len == dst.len);
    var i: usize = 0;
    while (i + 8 <= src.len) : (i += 8) {
        const x: @Vector(8, f16) = src[i..][0..8].*;
        dst[i..][0..8].* = @as(@Vector(8, f32), @floatCast(x));
    }
    for (src[i..], dst[i..]) |x, *y| y.* = @floatCast(x);
}

/// Used only for dry runs that never open files or load networks.
pub fn testMemory() Memory {
    const Probe = struct {
        fn alloc(_: ?*anyopaque, _: usize, _: usize) callconv(.c) ?*anyopaque {
            return null;
        }
        fn free(_: ?*anyopaque, _: ?*anyopaque) callconv(.c) void {
            unreachable;
        }
        fn external(_: ?*anyopaque, _: usize, _: u32) callconv(.c) ?*anyopaque {
            return null;
        }
        fn retain(_: ?*anyopaque, _: ?*anyopaque) callconv(.c) ?*@import("cutrans").Storage {
            return null;
        }
    };
    return .{ .context = null, .alloc = Probe.alloc, .free = Probe.free, .external = Probe.external, .retain = Probe.retain };
}
