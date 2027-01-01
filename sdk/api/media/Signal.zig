//! Request only the components this sample needs. Omission means both.
const ct = @import("../Cutrans.zig");

pub const Signal = enum(u8) {
    audio = 1,
    image = 2,
    both = 3,

    pub fn parse(c: ct.Call, request: ct.Value) ?Signal {
        const name = c.get(request, "signal") orelse return .both;
        const s = c.text(name) orelse return null;
        inline for (.{ Signal.audio, Signal.image, Signal.both }) |choice| {
            if (ct.equal(s, @tagName(choice))) return choice;
        }
        return null;
    }

    /// Call only while constructing an unpublished request.
    pub fn select(signal: Signal, c: ct.Call, request: ct.Value) bool {
        return request != null and c.putText(request, "signal", @tagName(signal));
    }

    pub fn value(c: ct.Call, image_value: ct.Value, audio_value: ct.Value) ct.Value {
        if (image_value == null and audio_value == null) return null;
        const result = c.object() orelse return null;
        if (image_value != null) c.put(result, "image", image_value);
        if (audio_value != null) c.put(result, "audio", audio_value);
        return result;
    }
};
