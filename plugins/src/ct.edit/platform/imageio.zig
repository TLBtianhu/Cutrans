//! Apple JPEG encoder. The caller owns the input pixels and copies the
//! compressed image synchronously, before ImageIO's CFData is released.
const Encoder = @This();
const CF = *const anyopaque;
extern "c" const kCGColorSpaceSRGB: CF;
extern "c" const kCGImageDestinationLossyCompressionQuality: CF;
extern "c" const kCFTypeDictionaryKeyCallBacks: opaque {};
extern "c" const kCFTypeDictionaryValueCallBacks: opaque {};
extern "c" fn CGColorSpaceCreateWithName(CF) ?CF;
extern "c" fn CFStringCreateWithBytes(?CF, [*]const u8, isize, u32, u8) ?CF;
extern "c" fn CFNumberCreate(?CF, isize, CF) ?CF;
extern "c" fn CFDictionaryCreate(?CF, [*]const CF, [*]const CF, isize, CF, CF) ?CF;
extern "c" fn CGDataProviderCreateWithData(?CF, CF, usize, ?CF) ?CF;
extern "c" fn CGImageCreate(usize, usize, usize, usize, usize, CF, u32, CF, ?CF, bool, u32) ?CF;
extern "c" fn CFDataCreateMutable(?CF, isize) ?CF;
extern "c" fn CFDataGetLength(CF) isize;
extern "c" fn CFDataGetBytePtr(CF) [*]const u8;
extern "c" fn CGImageDestinationCreateWithData(CF, CF, usize, ?CF) ?CF;
extern "c" fn CGImageDestinationAddImage(CF, CF, CF) void;
extern "c" fn CGImageDestinationFinalize(CF) u8;
extern "c" fn CGColorSpaceRelease(CF) void;
extern "c" fn CGImageRelease(CF) void;
extern "c" fn CGDataProviderRelease(CF) void;
extern "c" fn CFRelease(CF) void;

colors: CF,
options: CF,
format: CF,

pub fn init() ?Encoder {
    const quality: f64 = 0.92;
    const value = CFNumberCreate(null, 13, &quality) orelse return null; // kCFNumberDoubleType
    defer CFRelease(value);
    const options = CFDictionaryCreate(null, &.{kCGImageDestinationLossyCompressionQuality}, &.{value}, 1, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks) orelse return null;
    const format = CFStringCreateWithBytes(null, "public.jpeg", 11, 0x08000100, 0) orelse {
        CFRelease(options);
        return null;
    };
    const colors = CGColorSpaceCreateWithName(kCGColorSpaceSRGB) orelse {
        CFRelease(format);
        CFRelease(options);
        return null;
    };
    return .{ .colors = colors, .options = options, .format = format };
}
pub fn deinit(e: Encoder) void {
    CGColorSpaceRelease(e.colors);
    CFRelease(e.options);
    CFRelease(e.format);
}
pub fn encode(e: Encoder, sink: anytype, w: usize, h: usize, rgbx: []const u8) bool {
    const provider = CGDataProviderCreateWithData(null, rgbx.ptr, rgbx.len, null) orelse return false;
    defer CGDataProviderRelease(provider);
    const image = CGImageCreate(w, h, 8, 32, 4 * w, e.colors, 0x4005, provider, null, false, 0) orelse return false;
    defer CGImageRelease(image);
    const data = CFDataCreateMutable(null, 0) orelse return false;
    defer CFRelease(data);
    const dest = CGImageDestinationCreateWithData(data, e.format, 1, null) orelse return false;
    defer CFRelease(dest);
    CGImageDestinationAddImage(dest, image, e.options);
    if (CGImageDestinationFinalize(dest) == 0 or CFDataGetLength(data) <= 0) return false;
    sink.bytes(CFDataGetBytePtr(data)[0..@intCast(CFDataGetLength(data))]);
    return true;
}
