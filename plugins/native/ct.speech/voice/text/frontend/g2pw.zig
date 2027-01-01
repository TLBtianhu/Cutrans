// G2PW-BERT. One sentence row is broadcast across all its polyphonic characters.
// The simplified BERT features consumed by GPT are produced separately in chinese.zig.
const std = @import("std");
const c = @import("common.zig");
const ort = @import("ort");
const onnx = @import("../../onnx.zig");
const Str = c.Str;
pub const label_count = 1305;
pub const Session = struct {
    runtime: onnx.Runtime,
    session: ?*ort.OrtSession = null,
    mem: ?*ort.OrtMemoryInfo = null,
    pub fn load(file: [:0]const u8) !Session {
        var self = Session{ .runtime = try onnx.acquire() };
        errdefer self.deinit();
        const api = self.runtime.api;
        var opts: ?*ort.OrtSessionOptions = null;
        try self.check(api.CreateSessionOptions.?(&opts));
        defer api.ReleaseSessionOptions.?(opts);
        try self.check(api.SetIntraOpNumThreads.?(opts, 2));
        if (std.mem.endsWith(u8, file, ".ort")) {
            try self.check(api.AddSessionConfigEntry.?(opts, "session.use_memory_mapped_ort_model", "1"));
            try self.check(api.AddSessionConfigEntry.?(opts, "session.use_ort_model_bytes_for_initializers", "1"));
            // This mapped reading dictionary is large enough that a second,
            // packed weight layout stays in the system heap after closure.
            // Leave the independently shipped Japanese models unchanged.
            if (std.mem.eql(u8, std.fs.path.basename(file), "g2pW.ort"))
                try self.check(api.AddSessionConfigEntry.?(opts, "session.disable_prepacking", "1"));
        }
        try self.check(api.CreateCpuMemoryInfo.?(ort.OrtArenaAllocator, ort.OrtMemTypeDefault, &self.mem));
        try self.check(api.CreateSession.?(self.runtime.env, file, opts, &self.session));
        return self;
    }
    pub fn deinit(self: *Session) void {
        if (self.session != null) self.runtime.api.ReleaseSession.?(self.session);
        if (self.mem != null) self.runtime.api.ReleaseMemoryInfo.?(self.mem);
        self.runtime.release();
        self.* = undefined;
    }
    pub fn check(self: *const Session, st: ort.OrtStatusPtr) !void {
        if (st) |e| {
            self.runtime.api.ReleaseStatus.?(e);
            return error.PolyphoneInference;
        }
    }
    fn tensor(self: *Session, values: anytype, dims: []const i64) !?*ort.OrtValue {
        const bytes = std.mem.sliceAsBytes(values);
        const kind = if (@TypeOf(values[0]) == f32) ort.ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT else ort.ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64;
        var v: ?*ort.OrtValue = null;
        try self.check(self.runtime.api.CreateTensorWithDataAsOrtValue.?(self.mem, bytes.ptr, bytes.len, dims.ptr, dims.len, kind, &v));
        return v;
    }
    pub fn predict(self: *Session, a: c.A, tokens: []i64, positions: []i64, chars: []i64, mask: []f32, predictions: []usize) !void {
        const n = positions.len;
        std.debug.assert(n > 0 and n == chars.len and n == predictions.len and mask.len == n * label_count);
        const types = try a.alloc(i64, tokens.len);
        const attention = try a.alloc(i64, tokens.len);
        @memset(types, 0);
        @memset(attention, 1);
        const sentence = [_]i64{ 1, @intCast(tokens.len) };
        const dims = [_]i64{@intCast(n)};
        const api = self.runtime.api;
        var ins: [6]?*ort.OrtValue = @splat(null);
        defer for (ins) |v| {
            if (v != null) api.ReleaseValue.?(v);
        };
        ins[0] = try self.tensor(tokens, &sentence);
        ins[1] = try self.tensor(types, &sentence);
        ins[2] = try self.tensor(attention, &sentence);
        ins[3] = try self.tensor(mask, &.{ @intCast(n), label_count });
        ins[4] = try self.tensor(chars, &dims);
        ins[5] = try self.tensor(positions, &dims);
        const names = [_][*c]const u8{ "input_ids", "token_type_ids", "attention_mask", "phoneme_mask", "char_ids", "position_ids" };
        const out = [_][*c]const u8{"probs"};
        var probs: ?*ort.OrtValue = null;
        defer if (probs != null) api.ReleaseValue.?(probs);
        try self.check(api.Run.?(self.session, null, &names, @ptrCast(&ins), ins.len, &out, 1, &probs));
        var info: ?*ort.OrtTensorTypeAndShapeInfo = null;
        try self.check(api.GetTensorTypeAndShape.?(probs, &info));
        defer api.ReleaseTensorTypeAndShapeInfo.?(info);
        var size: usize = 0;
        var kind: ort.ONNXTensorElementDataType = undefined;
        try self.check(api.GetTensorShapeElementCount.?(info, &size));
        try self.check(api.GetTensorElementType.?(info, &kind));
        if (size != mask.len or kind != ort.ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT) return error.BadPolyphoneModel;
        var raw: ?*anyopaque = null;
        try self.check(api.GetTensorMutableData.?(probs, &raw));
        const data: [*]const f32 = @ptrCast(@alignCast(raw orelse return error.BadPolyphoneModel));
        for (predictions, 0..) |*id, i| {
            const row = data[i * label_count ..][0..label_count];
            var best: usize = 0;
            for (row, 0..) |x, j| if (x > row[best]) {
                best = j;
            };
            if (mask[i * label_count + best] == 0) return error.BadPolyphoneModel;
            id.* = best;
        }
    }
};
