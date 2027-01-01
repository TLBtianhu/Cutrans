//! Reads the document of ct.singing. Beats become seconds, notes are put in
//! order, and one voice can only sing one note at a time.
const std = @import("std");
const ct = @import("cutrans");
const vocal = @import("vocal.zig");
const lib = @import("bank.zig");
const s = @import("signals.zig");
const A = std.mem.Allocator;
const V = ct.Value;
const shortest = 0.012;

fn num(c: *ct.CT, o: V, key: [*:0]const u8) f64 {
    return c.number.?(c.get.?(o, key));
}
fn small(c: *ct.CT, o: V, key: [*:0]const u8) f32 {
    return @floatCast(num(c, o, key));
}
fn text(c: *ct.CT, o: V, key: [*:0]const u8) []const u8 {
    const t = c.text.?(c.get.?(o, key)) orelse return "";
    return std.mem.span(@as([*:0]const u8, @ptrCast(t)));
}
fn choice(comptime E: type, c: *ct.CT, o: V, key: [*:0]const u8, default: E) E {
    return std.meta.stringToEnum(E, text(c, o, key)) orelse default;
}

const Clock = @import("tempo").Clock;

const Slot = struct { row: usize, start: f64, end: f64 };
/// Resolve overlaps before reading pronunciation, bends or the bank. Equal
/// starts follow the written row order, so the last matching row wins.
pub fn timeline(a: A, c: *ct.CT, values: V) ![]Slot {
    const rows = c.get.?(values, "notes");
    const clock = try Clock.read(a, c, values);
    const all = try a.alloc(Slot, c.count.?(rows));
    for (all, 0..) |*slot, i| {
        const row = c.at.?(rows, i);
        const beat = num(c, row, "beat");
        slot.* = .{ .row = i, .start = clock.seconds(beat), .end = clock.seconds(beat + num(c, row, "duration")) };
    }
    std.mem.sort(Slot, all, {}, struct {
        fn less(_: void, x: Slot, y: Slot) bool {
            return if (x.start == y.start) x.row < y.row else x.start < y.start;
        }
    }.less);
    // The note that begins later wins. A note left with no room is mute.
    var n: usize = 0;
    for (all) |slot| {
        while (n > 0 and slot.start < all[n - 1].start + shortest) n -= 1;
        if (n > 0 and all[n - 1].end > slot.start) all[n - 1].end = slot.start;
        all[n] = slot;
        all[n].end = @min(@max(slot.end, slot.start + shortest), slot.start + 90);
        n += 1;
    }
    return all[0..n];
}

pub const Score = struct {
    slots: []Slot,
    notes: []vocal.Note,
    params: vocal.Params,

    /// Only the notes that can be heard between two times are read in full.
    pub fn read(a: A, c: *ct.CT, values: V, from: f64, to: f64) !Score {
        const rows = c.get.?(values, "notes");
        const live = try timeline(a, c, values);
        const n = live.len;
        var lo: usize = 0;
        while (lo < n and live[lo].end <= from - 0.12) lo += 1;
        const tie = struct {
            fn is(cc: *ct.CT, r: V, slot: Slot) bool {
                return std.mem.eql(u8, text(cc, cc.at.?(r, slot.row), "link"), "tie");
            }
        }.is;
        while (lo > 0 and lo < n and tie(c, rows, live[lo])) lo -= 1;
        lo -|= 2;
        var hi = lo;
        while (hi < n and live[hi].start < to + 0.21) hi += 1;
        while (hi < n and tie(c, rows, live[hi])) hi += 1;
        hi = @min(n, hi + 2);

        const notes = try a.alloc(vocal.Note, hi - lo);
        for (notes, live[lo..hi]) |*out, slot| {
            const row = c.at.?(rows, slot.row);
            const length = slot.end - slot.start;
            const bends = c.get.?(row, "bend");
            const points = try a.alloc(vocal.Point, c.count.?(bends));
            var used: usize = 0;
            for (0..points.len) |i| {
                const p = c.at.?(bends, i);
                const time = num(c, p, "at") * length;
                if (used > 0 and time <= points[used - 1].time) continue;
                points[used] = .{ .time = time, .cents = small(c, p, "cents") };
                used += 1;
            }
            const lead = small(c, row, "lead");
            out.* = .{
                .start = slot.start,
                .duration = length,
                .lyric = text(c, row, "lyric"),
                .pitch = small(c, row, "pitch"),
                .alias = text(c, row, "alias"),
                .color = choice(@FieldType(vocal.Note, "color"), c, row, "color", .plain),
                .style = choice(@FieldType(vocal.Note, "style"), c, row, "style", .auto),
                .link = choice(vocal.Link, c, row, "link", .auto),
                .level = small(c, row, "level"),
                .consonant = small(c, row, "consonant"),
                .lead_ms = if (lead > 0) lead else null,
                .formant = small(c, row, "formant"),
                .slide_ms = small(c, row, "slide"),
                .attack_cents = small(c, row, "attack"),
                .tail_cents = small(c, row, "tail"),
                .vibrato_cents = small(c, row, "vibrato"),
                .vibrato_hz = small(c, row, "vibratoRate"),
                .vibrato_start = small(c, row, "vibratoStart"),
                .points = points[0..used],
            };
        }
        return .{ .slots = live[lo..hi], .notes = notes, .params = .{
            .level = @exp2(small(c, values, "gain") / 6.0206),
            .transpose = small(c, values, "transpose"),
            .formant = small(c, values, "formant"),
            .vibrato = small(c, values, "vibrato"),
            .speed = small(c, values, "speed"),
            .articulation = small(c, values, "articulation"),
            .vcv_trim = small(c, values, "trim"),
        } };
    }
    pub fn part(self: *const Score, rate: f64) vocal.Part {
        return .{ .notes = self.notes, .params = self.params, .rate = @floatCast(rate) };
    }
};

const files = switch (@import("builtin").os.tag) {
    .windows => @import("platform/windows.zig"),
    .linux, .macos => @import("platform/posix.zig"),
    else => @compileError("Missing voicebank file mapping for this target"),
};

/// Assets are already backed by this call. A package mapping either belongs
/// to the runtime or is private to the current call if retention was refused.
pub const Bank = struct {
    value: lib.Bank,
    owner: union(enum) { asset, lease: ct.Lease, private: ct.Memory.Ticket } = .asset,

    pub fn release(self: Bank) void {
        switch (self.owner) {
            .asset => {},
            .lease => |lease| lease.release(),
            .private => |ticket| {
                files.unmap(self.value.raw);
                ticket.release();
            },
        }
    }

    const Mapping = struct {
        value: lib.Bank,
        ticket: ct.Memory.Ticket,

        fn open(file: files.File, memory: *ct.Memory) !Mapping {
            const ticket = memory.account(file.size, .known) orelse return error.OutOfMemory;
            errdefer ticket.release();
            const bytes = try file.map();
            errdefer files.unmap(bytes);
            return .{ .value = lib.Bank.open(bytes) orelse return error.InvalidBank, .ticket = ticket };
        }
    };
    fn create(arg: ?*anyopaque, memory: *ct.Memory) callconv(.c) ?*anyopaque {
        const file: *const files.File = @ptrCast(@alignCast(arg.?));
        const item = memory.allocator().create(Mapping) catch return null;
        item.* = Mapping.open(file.*, memory) catch {
            memory.allocator().destroy(item);
            return null;
        };
        return item;
    }
    fn destroy(ptr: ?*anyopaque, memory: *ct.Memory) callconv(.c) void {
        const item: *Mapping = @ptrCast(@alignCast(ptr.?));
        files.unmap(item.value.raw);
        item.ticket.release();
        memory.allocator().destroy(item);
    }
    fn borrow(c: ct.Call, selection: ct.String) !Bank {
        const path = c.file(selection, "") orelse return error.BankUnavailable;
        var file = try files.File.init(c.allocator(), path);
        defer file.deinit();
        if (c.fileDigest(selection, "")) |digest| {
            // Fixed-width SHA-256 followed by the resource identifier. One
            // package can export several banks, even under the same title.
            var buffer: [4096]u8 = undefined;
            const key = std.fmt.bufPrint(&buffer, "{s}{s}", .{ digest, selection }) catch return error.InvalidBank;
            var status: ct.InstanceStatus = .unavailable;
            if (c.acquire(.{
                .status = &status,
                .kind = "utau/2",
                .key = key,
                .hint_bytes = file.size + @sizeOf(Mapping),
            }, &file, create, destroy)) |lease| {
                const item: *const Mapping = @ptrCast(@alignCast(lease.object));
                return .{ .value = item.value, .owner = .{ .lease = lease } };
            }
            if (status == .cancelled) return error.Cancelled;
            if (status != .budget) return error.BankUnavailable;
        }
        if (c.cancelled()) return error.Cancelled;
        const mapping = try Mapping.open(file, c.memory());
        return .{ .value = mapping.value, .owner = .{ .private = mapping.ticket } };
    }
};

pub fn bank(raw: *ct.CT, values: V) !?Bank {
    const c = ct.Call{ .raw = raw };
    if (c.text(c.get(values, "singer"))) |key| if (key[0] != 0) {
        return try Bank.borrow(c, key);
    };
    const id = c.number(values, "bank");
    if (id < 1) return null;
    const bytes = c.data(c.asset(@intFromFloat(id))) orelse return error.BankUnavailable;
    return .{ .value = lib.Bank.open(bytes) orelse return error.InvalidBank };
}
