// Cutrans ABI 49. Optional ARC helpers for a macOS platform bridge.
// The format owner specifies colour, alpha, coordinate and pixel semantics.
#pragma once
#include "Cutrans.h"
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>

// A transport tag, independent of the logical projection name. The retained
// payload is immutable: [texture, one-shot shared event, ordered command list].
#define CT_METAL_TEXTURE "ct.metal.texture"

typedef struct {
    id<MTLCommandBuffer> commands;
    NSMutableOrderedSet<id<MTLCommandBuffer>> *inputs;
} CTMetalPass;

static inline CTMetalPass CTMetalBegin(id<MTLCommandQueue> queue) {
    CTMetalPass pass = { [queue commandBuffer], [NSMutableOrderedSet orderedSet] };
    return pass;
}

// Call between encoders. Never use this texture as a write target.
static inline id<MTLTexture> CTMetalInput(CT *c, CTV input, CTMetalPass *pass,
                                           MTLPixelFormat expected) {
    NSArray *frame = (__bridge NSArray *)c->deviceHandle(c, input, CT_METAL_TEXTURE);
    if (!frame) return nil;
    id<MTLTexture> texture = frame[0];
    if (!pass || !pass->inputs || !pass->commands.retainedReferences ||
        pass->commands.device != texture.device || texture.pixelFormat != expected) {
        c->fail(c, "Metal input requires a compatible device, command buffer and pixel format");
        return nil;
    }
    [pass->commands encodeWaitForEvent:frame[1] value:1];
    [pass->inputs addObjectsFromArray:frame[2]];
    return texture;
}

static inline void ct_metal_wait(void *opaque) {
    NSArray *frame = (__bridge NSArray *)opaque;
    for (id<MTLCommandBuffer> command in frame[2]) [command waitUntilCompleted];
}

static inline void ct_metal_release(void *opaque) {
    // Even an unused result may have a completion handler in this module.
    // Drain our own submission before the host is free to unload its code.
    NSArray *frame = (__bridge_transfer NSArray *)opaque;
    id<MTLCommandBuffer> last = [frame[2] lastObject];
    [last waitUntilCompleted];
}

// End all encoders first. This function commits the command buffer.
static inline CTV CTMetalPublish(CT *c, CTMetalPass *pass, id<MTLTexture> output) {
    if (!pass || !pass->inputs || !pass->commands.retainedReferences ||
        pass->commands.status != MTLCommandBufferStatusNotEnqueued ||
        !output || pass->commands.device != output.device ||
        output.textureType != MTLTextureType2D || output.framebufferOnly ||
        output.storageMode == MTLStorageModeMemoryless) {
        return c->fail(c, "Metal requires a fresh pass and a persistent 2D output on its device");
    }
    id<MTLSharedEvent> ready = [output.device newSharedEvent];
    if (!ready) return c->fail(c, "Metal shared event unavailable");
    [pass->commands encodeSignalEvent:ready value:1];
    [pass->commands addCompletedHandler:^(id<MTLCommandBuffer> command) {
        // A failed producer may not have signalled. Wake dependent queues;
        // the terminal reader checks *every* command before exposing pixels.
        if (command.status == MTLCommandBufferStatusError) ready.signaledValue = 1;
    }];
    [pass->inputs addObject:pass->commands];
    NSArray *frame = @[output, ready, [pass->inputs.array copy]];
    [pass->commands commit];
    void *opaque = (__bridge_retained void *)frame;
    CTV result = c->resource(c, CT_METAL_TEXTURE, opaque, output.allocatedSize,
                             ct_metal_release, ct_metal_wait);
    if (!result) ct_metal_release(opaque);
    return result;
}

static inline id<MTLTexture> ct_metal_ready(CT *c, CTV input) {
    NSArray *frame = (__bridge NSArray *)c->handle(c, input, CT_METAL_TEXTURE);
    if (!frame) return nil;
    for (id<MTLCommandBuffer> command in frame[2]) {
        if (command.status != MTLCommandBufferStatusCompleted) {
            c->fail(c, "Metal command failed in the projection chain");
            return nil;
        }
    }
    return frame[0];
}

// Explicit CPU synchronization point. A private texture still needs a blit
// into shared storage, and a managed texture needs synchronization first.
static inline id<MTLTexture> CTMetalFinish(CT *c, CTV input, MTLPixelFormat expected) {
    id<MTLTexture> texture = ct_metal_ready(c, input);
    if (!texture) return nil;
    if (texture.pixelFormat != expected) {
        c->fail(c, "Incompatible Metal output pixel format");
        return nil;
    }
    return texture;
}

static inline void ct_metal_drop_display(void *native) {
    (void)(__bridge_transfer id<MTLTexture>)native;
}

// ct_play only: an image terminal or the image field of an AV terminal.
// Top-left origin, display sRGB bytes, alpha premultiplied in encoded space.
// Synchronize and check even ancestor commands before publishing any image.
// The output aliases the original immutable allocation. No CPU pixel access.
static inline CTV CTMetalDisplay(CT *c, CTV input) {
    id<MTLTexture> texture = ct_metal_ready(c, input);
    if (!texture) return NULL;
    if ((texture.pixelFormat != MTLPixelFormatRGBA8Unorm &&
         texture.pixelFormat != MTLPixelFormatBGRA8Unorm) ||
        texture.device != MTLCreateSystemDefaultDevice() ||
        texture.mipmapLevelCount != 1 ||
        (texture.usage != MTLTextureUsageUnknown && !(texture.usage & MTLTextureUsageShaderRead))) {
        return c->fail(c, "Metal display requires a sampleable RGBA8Unorm or BGRA8Unorm texture on the default device");
    }
    void *native = (__bridge_retained void *)texture;
    // CTMetalPublish already charged the allocation to this evaluation.
    CTV result = c->resource(c, "ct.metal.display", native, 0, ct_metal_drop_display, NULL);
    if (!result) ct_metal_drop_display(native);
    return result;
}
