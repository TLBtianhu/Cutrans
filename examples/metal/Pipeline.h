#pragma once
#import "Device.h"

// Use a distinct command queue for each kernel. All pixels on this edge
// are RGBA8Uint in a private texture. Only the monitor may read them back.
static inline CTV renderPass(CT *c, NSString *shader, CTV frame, uint32_t parameter) {
    AtelierDevice kit __attribute__((cleanup(releaseDevice))) = {0};
    if (!setup(c, shader, &kit)) return NULL;
    id<MTLDevice> device = kit.queue.device;
    CTMetalPass pass = CTMetalBegin(kit.queue);
    if (!pass.commands) return c->fail(c, "No Metal command buffer");
    NSUInteger width = c->number(c->get(c->request, "width"));
    NSUInteger height = c->number(c->get(c->request, "height"));
    id<MTLTexture> input = nil;
    if (frame) {
        input = CTMetalInput(c, frame, &pass, MTLPixelFormatRGBA8Uint);
        if (!input) return NULL;
        if (input.width != width || input.height != height) return c->fail(c, "Unexpected dimensions");
    }
    MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Uint
                                                      width:width height:height mipmapped:NO];
    desc.storageMode = MTLStorageModePrivate;
    desc.usage = MTLTextureUsageShaderWrite | MTLTextureUsageShaderRead;
    id<MTLTexture> output = [device newTextureWithDescriptor:desc];
    if (!output) return c->fail(c, "Metal texture allocation failed");

    id<MTLComputeCommandEncoder> encoder = [pass.commands computeCommandEncoder];
    if (!encoder) return c->fail(c, "No compute encoder");
    [encoder setComputePipelineState:kit.pipeline];
    [encoder setTexture:output atIndex:0];
    if (input) [encoder setTexture:input atIndex:1];
    [encoder setBytes:&parameter length:sizeof(parameter) atIndex:0];
    [encoder dispatchThreads:MTLSizeMake(width, height, 1) threadsPerThreadgroup:MTLSizeMake(8, 8, 1)];
    [encoder endEncoding];
    return publishPass(c, &kit, &pass, output);
}
