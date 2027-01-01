// GPU-only replacement for the player in examples/metal.
// Exercise channel order, alpha, storage and rejected deliveries by sampling
// fixed test times. The sky and its nested effect are unchanged.
#import "../../Device.h"

static NSString *const convert =
    @"#include <metal_stdlib>\nusing namespace metal;\n"
    "kernel void paint(texture2d<uint, access::read> src [[texture(0)]],"
    "                  texture2d<float, access::write> dst [[texture(1)]],"
    "                  uint2 p [[thread_position_in_grid]]) {"
    "  uint4 v = src.read(p);"
    "  if (!p.y && !p.x) v = uint4(75, 27, 16, 128);"
    "  if (!p.y && p.x == 1) v = uint4(0);"
    "  dst.write(float4(v) / 255.0f, p);"
    "}";

static CTV render(CT *c, CTV source) {
    // A retained immutable allocation can be returned in a later delivery.
    // Keep only the texture, never a CT/CTV or a borrowed frame wrapper.
    static id<MTLTexture> saved;
    static __weak id<MTLTexture> witness;
    int fixture = c->number(c->get(c->request, "t"));
    if (fixture == 109 && witness) return c->fail(c, "Texture still alive after final release");
    if (fixture == 105) return CTMetalDisplay(c, source); // unconverted integer texture
    AtelierDevice kit __attribute__((cleanup(releaseDevice))) = {0};
    if (!setup(c, convert, &kit)) return NULL;
    CTMetalPass pass = CTMetalBegin(kit.queue);
    id<MTLTexture> input = CTMetalInput(c, source, &pass, MTLPixelFormatRGBA8Uint);
    if (!input) return NULL;
    if (fixture == 108) {
        id<MTLTexture> same;
        @synchronized (convert) { same = saved; saved = nil; }
        if (!same) return c->fail(c, "First presentation missing");
        CTV next = publishPass(c, &kit, &pass, same);
        return next ? CTMetalDisplay(c, next) : NULL;
    }
    MTLPixelFormat fmt = fixture & 1 ? MTLPixelFormatBGRA8Unorm : MTLPixelFormatRGBA8Unorm;
    MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:fmt
                            width:input.width - (fixture == 104) height:input.height mipmapped:NO];
    desc.storageMode = (fixture == 102 || fixture == 103) ? MTLStorageModeShared : MTLStorageModePrivate;
    desc.usage = MTLTextureUsageShaderWrite;
    if (fixture != 106) desc.usage |= MTLTextureUsageShaderRead;
    id<MTLTexture> output = [kit.queue.device newTextureWithDescriptor:desc];
    if (!output) return c->fail(c, "Missing display texture");
    id<MTLComputeCommandEncoder> encoder = [pass.commands computeCommandEncoder];
    if (!encoder) return c->fail(c, "Missing display encoder");
    [encoder setComputePipelineState:kit.pipeline];
    [encoder setTexture:input atIndex:0];
    [encoder setTexture:output atIndex:1];
    [encoder dispatchThreads:MTLSizeMake(output.width, output.height, 1)
       threadsPerThreadgroup:MTLSizeMake(8, 8, 1)];
    [encoder endEncoding];
    CTV ready = publishPass(c, &kit, &pass, output);
    if (!ready) return NULL;
    CTV image = CTMetalDisplay(c, ready);
    if (image && fixture == 107) {
        @synchronized (convert) { saved = output; witness = output; }
    }
    return image;
}

CTV atelierMonitor(CT *c, CTV source) {
    @autoreleasepool {
        CTV result = render(c, source);
#ifdef TEST_AV
        if (!result) return NULL;
        CTV out = c->object(c), audio = c->object(c);
        void *bytes;
        size_t samples = (size_t)c->number(c->get(c->request, "frames"));
        c->put(c, audio, "pcm", c->buffer(c, samples * sizeof(float), &bytes));
        c->put(c, audio, "latency", c->num(c, 0));
        c->put(c, audio, "channels", c->num(c, 1));
        c->put(c, out, "image", result);
        c->put(c, out, "audio", audio);
        return out;
#else
        return result;
#endif
    }
}
