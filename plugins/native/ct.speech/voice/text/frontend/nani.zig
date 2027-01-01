// Context-conditioned Japanese 何 reading using pyopenjtalk-plus's two ONNX files.
const c = @import("common.zig");
const Session = @import("g2pw.zig").Session;
const ort = @import("ort");
pub const Features = [*]const [*:0]const u8;
pub const Lookup = struct {
    enc_path: [:0]const u8,
    model_path: [:0]const u8,
    encoder: ?Session = null,
    model: ?Session = null,
    pub fn init(a: c.A, dir: c.Str) !Lookup {
        return .{ .enc_path = try c.path(a, dir, "ja/nani_enc.onnx"), .model_path = try c.path(a, dir, "ja/nani_model.onnx") };
    }
    pub fn deinit(self: *Lookup) void {
        if (self.encoder) |*s| s.deinit();
        if (self.model) |*s| s.deinit();
    }
    pub fn callback(context: *anyopaque, features: Features) callconv(.c) c_int {
        const self: *Lookup = @ptrCast(@alignCast(context));
        return self.classify(features) catch -1;
    }
    fn classify(self: *Lookup, features: Features) !c_int {
        if (self.encoder == null) self.encoder = try Session.load(self.enc_path);
        if (self.model == null) self.model = try Session.load(self.model_path);
        const enc = &self.encoder.?;
        const api = enc.runtime.api;
        var allocator: [*c]ort.OrtAllocator = null;
        try enc.check(api.GetAllocatorWithDefaultOptions.?(&allocator));
        var x: ?*ort.OrtValue = null;
        const shape = [_]i64{ 1, 6 };
        try enc.check(api.CreateTensorAsOrtValue.?(allocator, &shape, shape.len, ort.ONNX_TENSOR_ELEMENT_DATA_TYPE_STRING, &x));
        defer api.ReleaseValue.?(x);
        try enc.check(api.FillStringTensor.?(x, @ptrCast(features), 6));
        const input = [_][*c]const u8{"input"};
        const variable = [_][*c]const u8{"variable"};
        const probabilities = [_][*c]const u8{"probabilities"};
        var encoded: ?*ort.OrtValue = null;
        try enc.check(api.Run.?(enc.session, null, &input, @ptrCast(&x), 1, &variable, 1, &encoded));
        defer api.ReleaseValue.?(encoded);
        var probs: ?*ort.OrtValue = null;
        try enc.check(api.Run.?(self.model.?.session, null, &input, @ptrCast(&encoded), 1, &probabilities, 1, &probs));
        defer api.ReleaseValue.?(probs);
        var info: ?*ort.OrtTensorTypeAndShapeInfo = null;
        try enc.check(api.GetTensorTypeAndShape.?(probs, &info));
        defer api.ReleaseTensorTypeAndShapeInfo.?(info);
        var size: usize = 0;
        var kind: ort.ONNXTensorElementDataType = undefined;
        try enc.check(api.GetTensorShapeElementCount.?(info, &size));
        try enc.check(api.GetTensorElementType.?(info, &kind));
        if (size != 2 or kind != ort.ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT) return error.BadModel;
        var raw: ?*anyopaque = null;
        try enc.check(api.GetTensorMutableData.?(probs, &raw));
        const v: *const [2]f32 = @ptrCast(@alignCast(raw orelse return error.BadModel));
        return @intFromBool(v[1] > v[0]);
    }
};
