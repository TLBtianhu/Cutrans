//! Only mixing requires linking ct.multitrack. Reading a selected group
//! observes the selected keys and their catalog entries, never other names.
const std = @import("std");
const ct = @import("../Cutrans.zig");
const a = @import("root.zig");
const V = ct.Value;

extern fn ct_mix_add(dst: [*]f32, out: u32, src: [*]const f32, in: u32, frames: u32, gain: f32, map: ?[*]const f32) c_int;
extern fn ct_mix_aligned(dst: [*]f32, w: a.Window, channels: u32, src: a.PCM, gain: f32, map: ?[*]const f32) c_int;

pub fn mixAdd(dst: [*]f32, out: u32, src: [*]const f32, in: u32, frames: u32, gain: f32, map: ?[*]const f32) bool {
    return ct_mix_add(dst, out, src, in, frames, gain, map) != 0;
}

pub fn mixAligned(dst: [*]f32, w: a.Window, channels: u32, src: a.PCM, gain: f32, map: ?[*]const f32) bool {
    return ct_mix_aligned(dst, w, channels, src, gain, map) != 0;
}

pub fn trackKeysValid(c: ct.Call, rows: V, keys: V) bool {
    if (c.kind(rows) != ct.abi.CT_ARRAY or c.kind(keys) != ct.abi.CT_ARRAY) return false;
    for (0..c.count(keys)) |i| {
        const key = c.text(c.at(keys, i)) orelse return false;
        if (key[0] == 0 or c.byKey(rows, key) == null) return false;
        for (0..i) |j| if (ct.equal(key, c.slice(c.at(keys, j)) orelse return false)) return false;
    }
    return true;
}

pub fn tracksSelect(c: ct.Call, path: ct.String, rows: V, keys: V) V {
    if (!trackKeysValid(c, rows, keys)) return null;
    const query = c.object() orelse return null;
    c.put(query, "keys", keys);
    const ids = c.selectKeys(path, query);
    const count = if (c.count(keys) > 0) c.count(keys) else c.count(rows);
    return if (c.kind(ids) == ct.abi.CT_ARRAY and c.count(ids) == count) ids else null;
}

pub fn trackRequested(c: ct.Call, keys: V, id: V) bool {
    const key = c.text(id) orelse return false;
    if (key[0] == 0 or c.kind(keys) != ct.abi.CT_ARRAY) return false;
    const n = c.count(keys);
    if (n == 0) return true;
    for (0..n) |i| if (ct.equal(key, c.slice(c.at(keys, i)) orelse continue)) return true;
    return false;
}

pub fn trackValue(c: ct.Call, row: V, audio: V, layout: ct.String) V {
    const key = c.get(row, "$id");
    const name = c.get(row, "name");
    if (layout[0] == 0 or c.text(key) == null or c.text(name) == null or c.kind(audio) != ct.abi.CT_OBJECT) return null;
    const track = c.clone(audio) orelse return null;
    c.put(track, "$id", key);
    c.put(track, "name", name);
    if (!c.putText(track, "layout", layout)) return null;
    return track;
}

fn checkedLatency(c: ct.Call, rows: V, w: a.Window, additive: bool) ?u32 {
    if (!w.valid() or c.kind(rows) != ct.abi.CT_ARRAY) return null;
    var latency: u32 = 0;
    var channels: u32 = 0;
    var previous: []const u8 = "";
    for (0..c.count(rows)) |i| {
        const row = c.at(rows, i);
        const key = c.get(row, "$id");
        const id = c.slice(key) orelse return null;
        if (id.len == 0 or id.len > 64 or c.text(c.get(row, "name")) == null) return null;
        for (id) |b| if (!std.ascii.isAlphanumeric(b) and b != '-' and b != '_') return null;
        for (0..i) |j| if (c.matches(c.at(rows, j), "$id", id)) return null;
        const layout = c.text(c.get(row, "layout")) orelse return null;
        const pcm = a.read(c, row, w) orelse return null;
        if (layout[0] == 0 or (ct.equal(layout, "mono") and pcm.channels != 1) or
            (ct.equal(layout, "stereo") and pcm.channels != 2)) return null;
        if (additive and i > 0 and (channels != pcm.channels or !ct.equal(layout, previous))) return null;
        previous = std.mem.span(layout);
        channels = pcm.channels;
        latency = @max(latency, pcm.latency);
    }
    return latency;
}

pub fn multitrackValue(c: ct.Call, rows: V, w: a.Window, additive: bool) V {
    const latency = checkedLatency(c, rows, w, additive) orelse return null;
    const result = c.object() orelse return null;
    c.put(result, "tracks", rows);
    if (!c.putBool(result, "additive", additive) or !c.putNumber(result, "latency", @floatFromInt(latency))) return null;
    return result;
}

pub fn multitrackValid(c: ct.Call, projection: V, w: a.Window) bool {
    const flag = c.get(projection, "additive");
    const lag = c.get(projection, "latency");
    if (c.kind(flag) != ct.abi.CT_BOOL or c.kind(lag) != ct.abi.CT_NUMBER) return false;
    const latency = checkedLatency(c, c.get(projection, "tracks"), w, c.scalar(flag) != 0) orelse return false;
    return c.scalar(lag) == @as(f64, @floatFromInt(latency));
}

pub fn multitrackRead(c: ct.Call, source: u64, w: a.Window, keys: V) V {
    if (source == 0 or c.kind(keys) != ct.abi.CT_ARRAY) return null;
    const q = w.request(c) orelse return null;
    const filter = c.object() orelse return null;
    c.put(filter, "keys", keys);
    const catalog = c.catalogQuery(source, "tracks", filter) orelse return null;
    if (!trackKeysValid(c, catalog, keys) or (c.count(keys) > 0 and c.count(keys) != c.count(catalog))) return null;
    c.put(q, "trackKeys", keys);
    const projection = c.read(source, q) orelse return null;
    if (!multitrackValid(c, projection, w)) return null;
    const rows = c.get(projection, "tracks");
    if (c.count(rows) != c.count(catalog)) return null;
    for (0..c.count(rows)) |i| {
        const ref = c.at(catalog, i);
        const row = c.at(rows, i);
        inline for (.{ "$id", "name" }) |field| if (!c.matches(row, field, c.slice(c.get(ref, field)) orelse return null)) return null;
    }
    return projection;
}

pub fn multitrackMix(c: ct.Call, projection: V, w: a.Window, channels: u32) V {
    const bytes = a.size(w.frames, channels);
    if (bytes == 0 or !multitrackValid(c, projection, w) or c.number(projection, "additive") == 0) return null;
    const buffer = c.buffer(bytes) orelse return null;
    if (@intFromPtr(buffer.bytes.ptr) % @alignOf(f32) != 0) return null;
    const dst: [*]f32 = @ptrCast(@alignCast(buffer.bytes.ptr));
    const rows = c.get(projection, "tracks");
    for (0..c.count(rows)) |i| {
        const row = c.at(rows, i);
        const input = a.read(c, row, w) orelse return null;
        if (input.channels != channels and !c.matches(row, "layout", "mono") and !c.matches(row, "layout", "stereo")) return null;
        if (!mixAdd(dst, channels, input.samples.?, input.channels, w.frames, 1, null)) return null;
    }
    return a.value(c, buffer.value, channels, @intFromFloat(c.number(projection, "latency")));
}
