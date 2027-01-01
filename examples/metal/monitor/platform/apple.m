#import "../../Device.h"

CTV atelierMonitor(CT *c, CTV projection) {
    @autoreleasepool {
        AtelierDevice kit __attribute__((cleanup(releaseDevice))) = {0};
        if (!setup(c, nil, &kit)) return NULL;
        id<MTLDevice> device = kit.queue.device;
        CTMetalPass pass = CTMetalBegin(kit.queue);
        if (!pass.commands) return c->fail(c, "Metal device unavailable");
        id<MTLTexture> texture = CTMetalInput(c, projection, &pass, MTLPixelFormatRGBA8Uint);
        if (!texture) return NULL;
        NSUInteger w = texture.width, h = texture.height;
        MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:texture.pixelFormat
                                                          width:w height:h mipmapped:NO];
        desc.storageMode = MTLStorageModeShared;
        id<MTLTexture> shared = [device newTextureWithDescriptor:desc];
        if (!shared) return c->fail(c, "No display staging texture");
        id<MTLBlitCommandEncoder> blit = [pass.commands blitCommandEncoder];
        if (!blit) return c->fail(c, "No blit encoder");
        [blit copyFromTexture:texture toTexture:shared];
        [blit endEncoding];
        CTV staged = publishPass(c, &kit, &pass, shared);
        if (!staged) return NULL;
        id<MTLTexture> readable = CTMetalFinish(c, staged, MTLPixelFormatRGBA8Uint);
        if (!readable) return NULL;
        void *pixels = NULL;
        CTV image = c->buffer(c,w*h*4,&pixels);
        if (!image) return NULL;
        [readable getBytes:pixels bytesPerRow:w*4 fromRegion:MTLRegionMake2D(0,0,w,h) mipmapLevel:0];
        return image;
    }
}
