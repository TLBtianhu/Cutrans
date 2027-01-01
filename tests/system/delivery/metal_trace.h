// Test-only instrumentation inserted into temporary copies of the examples.
// Keep the signed SDK and the release examples byte-for-byte unchanged.
#import "Metal.h"
#include <stdio.h>

static void note(const char *event, void *opaque) {
    NSArray *frame=(__bridge NSArray *)opaque;
    id<MTLTexture> texture=frame[0];
    fprintf(stderr, "ctmetal %s %lu %s\n", event, (unsigned long)[frame[2] count],
        texture.storageMode==MTLStorageModePrivate ? "private" : "shared");
}
static void traceWait(void *opaque) {
    note("cpu", opaque);
    ct_metal_wait(opaque);
}
static void traceRelease(void *opaque) {
    note("drop", opaque);
    ct_metal_release(opaque);
}
typedef struct { CT hook; CT *original; } Probe;
static CTV registerTexture(CT *ct, const char *tag, void *payload, size_t cost,
                           void (*release)(void*), void (*wait)(void*)) {
    CT *original=((Probe *)ct)->original;
    note("publish", payload);
    return original->resource(original, tag, payload, cost, traceRelease, traceWait);
}
static void *borrowTexture(CT *ct, CTV value, const char *tag) {
    CT *original=((Probe *)ct)->original;
    void *payload=original->deviceHandle(original, value, tag);
    if (payload) note("borrow", payload);
    return payload;
}
static CTV publish(CT *c, CTMetalPass *pass, id<MTLTexture> texture) {
    Probe probe={*c,c};
    probe.hook.resource=registerTexture;
    return CTMetalPublish(&probe.hook, pass, texture);
}
static id<MTLTexture> borrow(CT *c, CTV value, CTMetalPass *pass, MTLPixelFormat format) {
    Probe probe={*c,c};
    probe.hook.deviceHandle=borrowTexture;
    return CTMetalInput(&probe.hook, value, pass, format);
}
#define CTMetalPublish publish
#define CTMetalInput borrow
