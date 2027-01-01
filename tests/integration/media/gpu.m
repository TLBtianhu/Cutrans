// Test-only ARC fixture. Pass the unmodified public SDK through the real CT
// bridge. Count fence calls at the callback boundary, not from timing.
#import "Metal.h"
#include <assert.h>

typedef struct {
    uint32_t deviceBorrows, waits, waitedCommands, releases, drained, displays;
} Counts;
static Counts counts;
Counts gpuCounts(void) { return counts; }

typedef struct { CT ct; CT *original; } Probe;
static void waitTexture(void *p) {
    counts.waits++;
    counts.waitedCommands += (uint32_t)[((__bridge NSArray *)p)[2] count];
    ct_metal_wait(p);
}
static void releaseTexture(void *p) {
    @autoreleasepool {
        id<MTLCommandBuffer> last = [((__bridge NSArray *)p)[2] lastObject];
        ct_metal_release(p);
        counts.releases++;
        if (last.status == MTLCommandBufferStatusCompleted) counts.drained++;
    }
}
static void dropDisplay(void *p) {
    counts.displays++;
    ct_metal_drop_display(p);
}
static CTV publish(CT *c, const char *tag, void *p, size_t cost,
                   void (*release)(void *), void (*wait)(void *)) {
    CT *orig = ((Probe *)c)->original;
    if (!strcmp(tag, CT_METAL_TEXTURE)) {
        assert(wait == ct_metal_wait && release == ct_metal_release);
        return orig->resource(orig, tag, p, cost, releaseTexture, waitTexture);
    }
    assert(!strcmp(tag,"ct.metal.display") && release == ct_metal_drop_display && !wait);
    return orig->resource(orig, tag, p, cost, dropDisplay, NULL);
}
static void *borrow(CT *c, CTV token, const char *tag) {
    CT *orig = ((Probe *)c)->original;
    void *p = orig->deviceHandle(orig, token, tag);
    if (p) counts.deviceBorrows++;
    return p;
}
static void copy(CTMetalPass *pass, id<MTLTexture> src, id<MTLTexture> dst) {
    id<MTLBlitCommandEncoder> blit = [pass->commands blitCommandEncoder];
    [blit copyFromTexture:src toTexture:dst];
    [blit endEncoding];
}
CTV gpuRender(CT *ctx, CTV values) {
    @autoreleasepool {
        counts = (Counts){0};
        Probe probe = {*ctx,ctx};
        CT *c = &probe.ct;
        c->resource = publish;
        c->deviceHandle = borrow;
        const int mode = (int)c->number(values);
        const size_t w = (size_t)c->number(c->get(c->request,"width"));
        const size_t h = (size_t)c->number(c->get(c->request,"height"));
        const MTLPixelFormat format = mode & 1 ? MTLPixelFormatBGRA8Unorm : MTLPixelFormatRGBA8Unorm;
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) return c->fail(c,"No Metal device");
        MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:format
                                              width:w height:h mipmapped:NO];
        desc.storageMode = MTLStorageModeShared;
        id<MTLTexture> src = [dev newTextureWithDescriptor:desc];
        desc.storageMode = MTLStorageModePrivate;
        id<MTLTexture> mid = [dev newTextureWithDescriptor:desc];
        if (!(mode & 2)) desc.storageMode = MTLStorageModeShared;
        id<MTLTexture> dst = [dev newTextureWithDescriptor:desc];
        if (!src || !mid || !dst) return c->fail(c,"Metal allocation failed");
        uint8_t *bytes = malloc(w*h*4);
        if (!bytes) return c->fail(c,"Host allocation failed");
        for (size_t i = 0; i < w*h; i++) {
            unsigned a = (i % 37 < 20) ? 255 : (i & 255);
            bytes[4*i + (mode & 1 ? 2 : 0)] = ((i & 255)*a+127)/255;
            bytes[4*i + 1] = (((i*7) & 255)*a+127)/255;
            bytes[4*i + (mode & 1 ? 0 : 2)] = (((i*17) & 255)*a+127)/255;
            bytes[4*i + 3] = a;
        }
        [src replaceRegion:MTLRegionMake2D(0,0,w,h) mipmapLevel:0 withBytes:bytes bytesPerRow:w*4];
        free(bytes);
        CTMetalPass first = CTMetalBegin([dev newCommandQueue]);
        copy(&first, src, mid);
        CTV upstream = CTMetalPublish(c, &first, mid);
        if (!upstream) return NULL;
        CTMetalPass second = CTMetalBegin([dev newCommandQueue]);
        id<MTLTexture> input = CTMetalInput(c, upstream, &second, format);
        if (input != mid || counts.waits || second.inputs.count != 1)
            return c->fail(c,"Unexpected host wait or device dependency");
        copy(&second, input, dst);
        CTV output = CTMetalPublish(c, &second, dst);
        if (mode & 4) return c->fail(c,"Injected failure after both submissions");
        return output;
    }
}
CTV gpuPlay(CT *ctx, CTV input) {
    @autoreleasepool {
        Probe probe = {*ctx,ctx};
        probe.ct.resource = publish;
        CTV result = CTMetalDisplay(&probe.ct, input);
        if (result && !ctx->handle(ctx, input, CT_METAL_TEXTURE)) return NULL;
        return result;
    }
}
