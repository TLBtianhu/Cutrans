// Apple implementation of backend.zig. No projection choices,
// frame cache, audio sample mapping or playback policy live here.
#include "Cutrans.h"
#import <AVFoundation/AVFoundation.h>
#import <AudioToolbox/AudioToolbox.h>
#import <ImageIO/ImageIO.h>
#import <VideoToolbox/VideoToolbox.h>

typedef struct { int64_t value; int32_t scale; } Stamp;
typedef struct { Stamp start, until; bool empty; } Segment;
typedef struct {
    CGImageRef still;
    size_t still_bytes, frame_bytes, segments;
    int32_t video_scale;
    uint32_t channels;
    double audio_start, audio_end;
    bool direct, compressed;
    const uint8_t *bytes;
} Info;
typedef struct { char text[512]; } Issue;
typedef bool (*Sink)(void *, const float *, uint32_t, double, double, double);
enum InputType { Movie, MP4, Wav, RawBytes };

static bool failure(Issue *issue, NSString *reason) {
    if (![reason getCString:issue->text maxLength:sizeof(issue->text) encoding:NSUTF8StringEncoding])
        issue->text[0]=0;
    return false;
}
static CMTime timeOf(const Stamp *s) { return CMTimeMake(s->value,s->scale); }
static bool stamp(CMTime t, Stamp *s) {
    if (!CMTIME_IS_NUMERIC(t) || t.epoch || t.timescale<=0) return false;
    *s=(Stamp){t.value,t.timescale};
    return true;
}

// Give CoreFoundation a reference to the storage itself. The allocator
// never frees a byte range. Its last release invokes the host directly,
// even when a framework still has a slice after the plugin was unloaded.
static id heldStorage(CTMemory *memory, void *token) {
    CTStorage *storage=memory->retain(memory->context,token);
    if (!storage) return nil;
    CFAllocatorContext context={0};
    CFAllocatorGetContext(kCFAllocatorNull,&context);
    context.info=storage->context;
    context.release=storage->release;
    CFAllocatorRef owner=CFAllocatorCreate(NULL,&context);
    if (!owner) storage->release(storage->context);
    return CFBridgingRelease(owner);
}

// An AVFoundation slice can outlive the loader. Keep the copied data and
// its single accounting ticket together until the last slice is released.
static id ownedRanges(NSData *data, id ticket) {
    if (!data || !ticket) return nil;
    CFAllocatorContext context={0};
    CFAllocatorGetContext(kCFAllocatorNull,&context);
    context.info=(__bridge_retained void *)@[data,ticket];
    context.release=CFRelease;
    CFAllocatorRef owner=CFAllocatorCreate(NULL,&context);
    if (!owner) CFRelease(context.info);
    return CFBridgingRelease(owner);
}

static NSData *spanOf(id owner, const uint8_t *data, size_t size) {
    return CFBridgingRelease(CFDataCreateWithBytesNoCopy(NULL,data,size,(__bridge CFAllocatorRef)owner));
}

// The loader owns immutable input. Never capture a decoder, CT value or
// callback buffer here. Multiple independent readers can request ranges.
@interface CT49DecodeBytes : NSObject <AVAssetResourceLoaderDelegate>
@property NSData *bytes;
@property id backing, framework;
@property NSString *type;
@end

@implementation CT49DecodeBytes
- (BOOL)resourceLoader:(AVAssetResourceLoader *)loader
    shouldWaitForLoadingOfRequestedResource:(AVAssetResourceLoadingRequest *)request {
    NSData *bytes = _bytes;
    AVAssetResourceLoadingContentInformationRequest *info = request.contentInformationRequest;
    info.contentType = _type;
    info.contentLength = bytes.length;
    info.byteRangeAccessSupported = YES;
    AVAssetResourceLoadingDataRequest *range = request.dataRequest;
    if (range && range.currentOffset >= 0 && range.requestedOffset >= 0) {
        size_t start=range.currentOffset;
        size_t base=MIN(bytes.length,(size_t)range.requestedOffset);
        size_t end=range.requestsAllDataToEndOfResource ? bytes.length :
            base+MIN(bytes.length-base,(size_t)range.requestedLength);
        // A request can cover the whole movie. A slice retains just its
        // backing data (never the reader) until AVFoundation is through.
        while (start<end && !request.cancelled) {
            @autoreleasepool {
                size_t n=MIN(end-start,1024u*1024u);
                NSData *slice=spanOf(_backing,(const uint8_t *)bytes.bytes+start,n);
                if (!slice) {
                    [request finishLoadingWithError:[NSError errorWithDomain:NSPOSIXErrorDomain code:ENOMEM userInfo:nil]];
                    return YES;
                }
                [range respondWithData:slice];
                start+=n;
            }
        }
    }
    if (!request.cancelled) [request finishLoading];
    return YES;
}
@end

// Only an index or a private reader owns this wrapper. The delegate does
// not own it, so finalization never runs on its own callback queue.
@interface CT49DecodeMovie : NSObject
@property CT49DecodeBytes *loader;
@property AVURLAsset *asset;
@property dispatch_queue_t queue;
@end
@implementation CT49DecodeMovie
- (void)dealloc {
    if (_queue) {
        [_asset.resourceLoader setDelegate:nil queue:NULL];
        dispatch_sync(_queue, ^{});
    }
}
@end

// Published only after both track references have been obtained. Readers
// take their own strong references to the needed system objects, never to
// this borrowed index. AVURLAsset keeps its loader delegate weakly.
@interface CT49DecodeIndex : NSObject
@property CT49DecodeBytes *loader;
@property BOOL raw;
@property CT49DecodeMovie *movie;
@property AVAssetTrack *audio, *video;
@end
@implementation CT49DecodeIndex
@end

@interface CT49DecodeMedia : NSObject
@property CT49DecodeBytes *raw;
@property CT49DecodeMovie *movie;
@property AVAssetTrack *audio, *video;
@property AVAssetImageGenerator *generator;
@property CGImageRef still;
@property AVAssetReader *reader;
@property AVAssetReaderTrackOutput *output;
@property BOOL aac;
@end
@implementation CT49DecodeMedia
- (void)dealloc {
    if (_still) CGImageRelease(_still);
    [_reader cancelReading];
}
@end

#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
// The generator keeps the extra bits of a deeper format while it converts the
// colours. A forward pass into eight bits would round some of them otherwise.
static BOOL directPixels(AVAssetTrack *track) {
    if (track.formatDescriptions.count != 1) return NO;
    CMFormatDescriptionRef format = (__bridge CMFormatDescriptionRef)track.formatDescriptions[0];
    // Raw reader samples are in encoded pixels. The generator also applies
    // display geometry, so use it throughout for non-square pixels or a crop.
    CMVideoDimensions size = CMVideoFormatDescriptionGetDimensions(format);
    CGSize display = CMVideoFormatDescriptionGetPresentationDimensions(format,true,false);
    CGRect clean = CMVideoFormatDescriptionGetCleanAperture(format,true);
    if (display.width != size.width || display.height != size.height ||
        !CGRectEqualToRect(clean,CGRectMake(0,0,size.width,size.height))) return NO;
    FourCharCode codec = CMFormatDescriptionGetMediaSubType(format);
    if (codec == kCMVideoCodecType_H264) {
        // Baseline, Main, Extended and High are always 4:2:0 in eight bits.
        NSDictionary *atoms = (__bridge NSDictionary *)CMFormatDescriptionGetExtension(format,
            kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms);
        NSData *config = [atoms isKindOfClass:NSDictionary.class] ? atoms[@"avcC"] : nil;
        if (![config isKindOfClass:NSData.class] || config.length < 2) return NO;
        int profile = ((const uint8_t *)config.bytes)[1];
        return profile == 66 || profile == 77 || profile == 88 || profile == 100;
    }
    if (codec != kCMVideoCodecType_HEVC) return NO;
    NSNumber *bits = (__bridge NSNumber *)CMFormatDescriptionGetExtension(format,kCMFormatDescriptionExtension_BitsPerComponent);
    return bits.intValue == 8;
}
void *dec_index(const uint8_t *bytes, size_t length, enum InputType kind, CTMemory *memory,
                void *encoded, void *framework, bool *failed, Issue *issue) {
    @autoreleasepool { @try {
        CT49DecodeIndex *index=[CT49DecodeIndex new];
        CT49DecodeBytes *loader=[CT49DecodeBytes new];
        NSData *copy=[NSData dataWithBytes:bytes length:length];
        loader.backing=ownedRanges(copy,heldStorage(memory,encoded));
        loader.framework=heldStorage(memory,framework);
        if (!loader.backing || !loader.framework) return NULL;
        loader.bytes=spanOf(loader.backing,copy.bytes,length);
        if (!index || !loader.bytes) return NULL;
        index.loader=loader;
        if (kind==RawBytes) {
            index.raw=YES;
            return (__bridge_retained void *)index;
        }
        CGImageSourceRef image=CGImageSourceCreateWithData((__bridge CFDataRef)loader.bytes,NULL);
        if (image) {
            bool still;
            @try { still=CGImageSourceGetType(image) && CGImageSourceGetCount(image); }
            @finally { CFRelease(image); }
            if (still) return (__bridge_retained void *)index;
        }
        loader.type=kind==Wav ? @"com.microsoft.waveform-audio" :
            kind==MP4 ? @"public.mpeg-4" : @"com.apple.quicktime-movie";
        NSString *ext=kind==Wav ? @"wav" : kind==MP4 ? @"mp4" : @"mov";
        NSURL *url=[NSURL URLWithString:[NSString stringWithFormat:@"ctdecode://asset/%@.%@",
                                          NSUUID.UUID.UUIDString,ext]];
        CT49DecodeMovie *movie=[CT49DecodeMovie new];
        movie.loader=loader;
        movie.queue=dispatch_queue_create("ct.decode.bytes",DISPATCH_QUEUE_SERIAL);
        movie.asset=[AVURLAsset URLAssetWithURL:url options:@{AVURLAssetPreferPreciseDurationAndTimingKey:@YES}];
        if (!movie.asset || !movie.queue) return NULL;
        [movie.asset.resourceLoader setDelegate:loader queue:movie.queue];
        index.movie=movie;
        index.video=[movie.asset tracksWithMediaType:AVMediaTypeVideo].firstObject;
        index.audio=[movie.asset tracksWithMediaType:AVMediaTypeAudio].firstObject;
        if (!index.video && !index.audio) { *failed=true; return NULL; }
        return (__bridge_retained void *)index;
    } @catch (NSException *e) { failure(issue,e.reason); return NULL; } }
}

void *dec_open(const void *ref, bool picture, bool sound, Info *info, Issue *issue) {
    @autoreleasepool { @try {
        *info=(Info){0};
        CT49DecodeIndex *index=(__bridge CT49DecodeIndex *)ref;
        CT49DecodeMedia *src=[CT49DecodeMedia new];
        if (!src) return NULL;
        if (index.raw) {
            // Retain the backing and its tickets independently of the
            // shared index. An idle trim may retire the index at any time.
            src.raw=index.loader;
            info->bytes=src.raw.bytes.bytes;
            return (__bridge_retained void *)src;
        }
        if (!index.movie) {
            if (picture) {
                CGImageSourceRef image=CGImageSourceCreateWithData((__bridge CFDataRef)index.loader.bytes,NULL);
                if (!image) return NULL;
                @try { src.still=CGImageSourceCreateImageAtIndex(image,0,NULL); }
                @finally { CFRelease(image); }
                if (!src.still) return NULL;
                info->still=src.still;
                info->still_bytes=CGImageGetBytesPerRow(src.still)*CGImageGetHeight(src.still);
            }
            return (__bridge_retained void *)src;
        }
        if (picture) src.video=index.video;
        if (sound) src.audio=index.audio;
        if (src.video || src.audio) src.movie=index.movie;
        if (src.video) {
            AVAssetTrack *video=src.video;
            CGSize size=video.naturalSize;
            info->frame_bytes=(size_t)fabs(size.width)*(size_t)fabs(size.height)*4;
            info->video_scale=video.naturalTimeScale;
            NSArray<AVAssetTrackSegment *> *segments=video.segments;
            info->segments=MAX(1,segments.count);
            info->direct=directPixels(video) && CGAffineTransformIsIdentity(video.preferredTransform) &&
                (segments.count==0 || (segments.count==1 && !segments[0].empty &&
                  !CMTimeCompare(segments[0].timeMapping.source.duration,segments[0].timeMapping.target.duration)));
        }
        if (src.audio) {
            AVAssetTrack *track=src.audio;
            CMAudioFormatDescriptionRef desc=(__bridge CMAudioFormatDescriptionRef)track.formatDescriptions.firstObject;
            const AudioStreamBasicDescription *fmt=desc ? CMAudioFormatDescriptionGetStreamBasicDescription(desc) : NULL;
            info->channels=fmt && fmt->mChannelsPerFrame ? fmt->mChannelsPerFrame : UINT32_MAX;
            info->compressed=fmt && fmt->mFormatID!=kAudioFormatLinearPCM;
            info->audio_start=CMTimeGetSeconds(track.timeRange.start);
            info->audio_end=CMTimeGetSeconds(CMTimeRangeGetEnd(track.timeRange));
            src.aac=fmt && fmt->mFormatID==kAudioFormatMPEG4AAC && fmt->mFramesPerPacket==1024;
        }
        return (__bridge_retained void *)src;
    } @catch (NSException *e) { failure(issue,e.reason); return NULL; } }
}

void dec_close(void *ref) { @autoreleasepool { CFRelease(ref); } }

bool dec_segment(void *ref, size_t i, Segment *segment) {
    @autoreleasepool { @try {
        AVAssetTrack *track=((__bridge CT49DecodeMedia *)ref).video;
        NSArray<AVAssetTrackSegment *> *segments=track.segments;
        AVAssetTrackSegment *edit=segments.count ? segments[i] : nil;
        CMTimeRange range=edit ? edit.timeMapping.target : track.timeRange;
        segment->empty=edit.empty;
        return stamp(range.start,&segment->start) && stamp(CMTimeRangeGetEnd(range),&segment->until);
    } @catch (NSException *e) { return false; } }
}
bool dec_time(const Stamp *base, int64_t ticks, int32_t scale, Stamp *out) {
    return stamp(CMTimeAdd(timeOf(base),CMTimeMake(ticks,scale)),out);
}

CGImageRef dec_seek(void *ref, const Stamp *when, Stamp *actual, Issue *issue) {
    @autoreleasepool { @try {
        CT49DecodeMedia *src=(__bridge CT49DecodeMedia *)ref;
        if (!src.generator) {
            src.generator=[AVAssetImageGenerator assetImageGeneratorWithAsset:src.movie.asset];
            src.generator.appliesPreferredTrackTransform=YES;
            src.generator.requestedTimeToleranceBefore=kCMTimeZero;
            src.generator.requestedTimeToleranceAfter=kCMTimeZero;
        }
        NSError *error=nil;
        CMTime found=kCMTimeInvalid;
        CGImageRef frame=[src.generator copyCGImageAtTime:timeOf(when) actualTime:&found error:&error];
        if (!frame) failure(issue,error.localizedDescription);
        stamp(found,actual);
        return frame;
    } @catch (NSException *e) { failure(issue,e.reason); return NULL; } }
}

void dec_release(CGImageRef image) { CGImageRelease(image); }

void dec_end(void *ref) {
    @autoreleasepool {
        CT49DecodeMedia *src=(__bridge CT49DecodeMedia *)ref;
        [src.reader cancelReading];
        src.reader=nil;
        src.output=nil;
    }
}

bool dec_begin(void *ref, const Stamp *when) {
    @autoreleasepool { @try {
        CT49DecodeMedia *src=(__bridge CT49DecodeMedia *)ref;
        AVAssetReader *reader=[AVAssetReader assetReaderWithAsset:src.movie.asset error:NULL];
        AVAssetReaderTrackOutput *output=[AVAssetReaderTrackOutput assetReaderTrackOutputWithTrack:src.video
            outputSettings:@{(id)kCVPixelBufferPixelFormatTypeKey:@(kCVPixelFormatType_32BGRA)}];
        output.alwaysCopiesSampleData=NO;
        if (![reader canAddOutput:output]) return false;
        [reader addOutput:output];
        reader.timeRange=CMTimeRangeMake(timeOf(when),kCMTimePositiveInfinity);
        if (![reader startReading]) return false;
        src.reader=reader;
        src.output=output;
        return true;
    } @catch (NSException *e) { return false; } }
}

CMSampleBufferRef dec_pull(void *ref, Stamp *start, bool *failed) {
    @autoreleasepool { @try {
        CT49DecodeMedia *src=(__bridge CT49DecodeMedia *)ref;
        CMSampleBufferRef sample;
        while ((sample=[src.output copyNextSampleBuffer])) {
            if (!CMSampleBufferGetImageBuffer(sample)) { CFRelease(sample); continue; }
            if (stamp(CMSampleBufferGetPresentationTimeStamp(sample),start)) return sample;
            CFRelease(sample);
            *failed=true;
            return NULL;
        }
        *failed=src.reader.status!=AVAssetReaderStatusCompleted;
        return NULL;
    } @catch (NSException *e) { *failed=true; return NULL; } }
}

void dec_drop(CMSampleBufferRef sample) { CFRelease(sample); }
CGImageRef dec_image(CMSampleBufferRef sample) {
    CGImageRef image=NULL;
    if (VTCreateCGImageFromCVPixelBuffer(CMSampleBufferGetImageBuffer(sample),NULL,&image)) return NULL;
    return image;
}
bool dec_opaque(CGImageRef frame, size_t w, size_t h) {
    return CGImageGetWidth(frame)==w && CGImageGetHeight(frame)==h &&
        CGImageGetBitsPerPixel(frame)==32 && CGImageGetBitsPerComponent(frame)==8 &&
        CGImageGetAlphaInfo(frame)==kCGImageAlphaNoneSkipFirst;
}
bool dec_blit(CGImageRef picture, uint8_t *raw, size_t w, size_t h, size_t fullW, size_t fullH,
              size_t x, size_t y, bool strip) {
    CGColorSpaceRef colors=CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    if (!colors) return false;
    CGContextRef ctx=CGBitmapContextCreate(raw,w,h,8,w*4,colors,
        kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big);
    CGColorSpaceRelease(colors);
    if (!ctx) return false;
    CGRect rect=strip ? CGRectMake(0,0,w,h) : CGRectMake(-(double)x,(double)y+h-fullH,fullW,fullH);
    CGImageRef frame=strip ? CGImageCreateWithImageInRect(picture,CGRectMake(x,y,w,h)) : picture;
    if (frame) {
        CGContextSetBlendMode(ctx,kCGBlendModeCopy);
        CGContextSetInterpolationQuality(ctx,kCGInterpolationHigh);
        CGContextDrawImage(ctx,rect,frame);
        if (strip) CGImageRelease(frame);
    }
    CGContextRelease(ctx);
    return frame!=NULL;
}
void dec_parallel(size_t count, void *ctx, void (*work)(void *, size_t)) {
    dispatch_apply_f(count,DISPATCH_APPLY_AUTO,ctx,work);
}

static bool addPacket(CMSampleBufferRef packet, int channels, CMTime origin, void *context, Sink sink) {
    const AudioStreamBasicDescription *fmt = CMAudioFormatDescriptionGetStreamBasicDescription(
        CMSampleBufferGetFormatDescription(packet));
    if (!fmt || fmt->mSampleRate <= 0 || fmt->mChannelsPerFrame != channels ||
        fmt->mBytesPerFrame != channels * sizeof(float))
        return false;
    CMItemCount n=CMSampleBufferGetNumSamples(packet);
    if (n<0 || n>INT_MAX/channels) return false;
    CMBlockBufferRef block = CMSampleBufferGetDataBuffer(packet);
    size_t bytes = (size_t)n * channels * sizeof(float);
    if (!block || CMBlockBufferGetDataLength(block) < bytes) return false;
    char *ptr = NULL;
    size_t continuous = 0;
    if (CMBlockBufferGetDataPointer(block, 0, &continuous, NULL, &ptr)) return false;
    __attribute__((objc_precise_lifetime)) NSMutableData *copy = nil;
    if (continuous < bytes) {
        copy = [NSMutableData dataWithLength:bytes];
        ptr = copy.mutableBytes;
        if (CMBlockBufferCopyDataBytes(block, 0, bytes, ptr)) return false;
    }
    CMTime stamp=CMSampleBufferGetPresentationTimeStamp(packet);
    return sink(context,(const float *)ptr,n,fmt->mSampleRate,CMTimeGetSeconds(stamp),
                CMTimeGetSeconds(CMTimeSubtract(stamp,origin)));
}

// Let AVAssetReader demux AAC, but use a single Apple software codec for
// every seek. With automatic decoder selection identical input can produce
// distinct low bits, even with the same start and length on the same machine.
typedef struct {
    AudioStreamPacketDescription desc;
    const uint8_t *bytes;
    uint32_t channels;
} AACInput;

static OSStatus supplyAAC(AudioConverterRef converter, UInt32 *count, AudioBufferList *data,
                          AudioStreamPacketDescription **descriptions, void *opaque) {
    AACInput *input=opaque;
    if (!input->bytes || !*count) { *count=0; return kAudio_ParamError; }
    *count=1;
    data->mNumberBuffers=1;
    data->mBuffers[0]=(AudioBuffer){input->channels,input->desc.mDataByteSize,(void *)input->bytes};
    if (descriptions) *descriptions=&input->desc;
    input->bytes=NULL;
    return noErr;
}

static AudioConverterRef openAAC(CMAudioFormatDescriptionRef desc) {
    const AudioStreamBasicDescription *fmt=CMAudioFormatDescriptionGetStreamBasicDescription(desc);
    if (!fmt || fmt->mFormatID!=kAudioFormatMPEG4AAC || !fmt->mChannelsPerFrame) return NULL;
    UInt32 stride=fmt->mChannelsPerFrame*sizeof(float);
    AudioStreamBasicDescription out={
        .mFormatID=kAudioFormatLinearPCM, .mFormatFlags=kAudioFormatFlagIsFloat|kAudioFormatFlagIsPacked,
        .mSampleRate=fmt->mSampleRate, .mChannelsPerFrame=fmt->mChannelsPerFrame, .mBitsPerChannel=32,
        .mFramesPerPacket=1, .mBytesPerFrame=stride, .mBytesPerPacket=stride
    };
    AudioConverterRef converter=NULL;
    AudioClassDescription software={kAudioDecoderComponentType,fmt->mFormatID,'appl'};
    if (AudioConverterNewSpecific(fmt,&out,1,&software,&converter)) return NULL;
    size_t size=0;
    const void *cookie=CMAudioFormatDescriptionGetMagicCookie(desc,&size);
    if (size && (!cookie || size>UINT32_MAX ||
                 AudioConverterSetProperty(converter,kAudioConverterDecompressionMagicCookie,(UInt32)size,cookie))) {
        AudioConverterDispose(converter);
        return NULL;
    }
    return converter;
}

static bool addAAC(AudioConverterRef converter, CMSampleBufferRef packet, int channels, CMTime origin, void *context, Sink sink) {
    CMItemCount count=CMSampleBufferGetNumSamples(packet);
    if (!count) return true;
    const AudioStreamBasicDescription *fmt=CMAudioFormatDescriptionGetStreamBasicDescription(
        CMSampleBufferGetFormatDescription(packet));
    if (!fmt || fmt->mChannelsPerFrame!=channels || fmt->mFramesPerPacket!=1024 ||
        count<0 || count>INT_MAX/1024/channels) return false;
    CMBlockBufferRef block=CMSampleBufferGetDataBuffer(packet);
    if (!block) return false;
    size_t size=CMBlockBufferGetDataLength(block);
    NSMutableData *input=[NSMutableData dataWithLength:size];
    NSMutableData *buffer=[NSMutableData dataWithLength:(size_t)count*1024*channels*sizeof(float)];
    if (!input || !buffer || CMBlockBufferCopyDataBytes(block,0,size,input.mutableBytes)) return false;
    float *pcm=buffer.mutableBytes;
    size_t pos=0;
    for (CMItemCount i=0; i<count; ++i) {
        size_t bytes=CMSampleBufferGetSampleSize(packet,i);
        if (!bytes || bytes>UINT32_MAX || bytes>size-pos) return false;
        // Keep the converter call aligned across direct and nested renders.
        // On Apple Silicon an unaligned stack gave two rounding variants.
        _Alignas(64) AACInput src={{0,0,(UInt32)bytes},(const uint8_t *)input.bytes+pos,(UInt32)channels};
        UInt32 frames=1024;
        _Alignas(64) AudioBufferList dest={1,{{(UInt32)channels,frames*channels*(UInt32)sizeof(float),pcm+i*1024*channels}}};
        if (AudioConverterFillComplexBuffer(converter,supplyAAC,&src,&frames,&dest,NULL) || frames!=1024)
            return false;
        pos+=bytes;
    }
    // The output timestamp already excludes the decoder priming interval.
    // The raw packets still contain it, so locate their first frame explicitly.
    CMTime stamp=CMSampleBufferGetOutputPresentationTimeStamp(packet);
    CFDictionaryRef trim=CMGetAttachment(packet,kCMSampleBufferAttachmentKey_TrimDurationAtStart,NULL);
    if (trim) stamp=CMTimeSubtract(stamp,CMTimeMakeFromDictionary(trim));
    return sink(context,pcm,(uint32_t)count*1024,fmt->mSampleRate,CMTimeGetSeconds(stamp),
                CMTimeGetSeconds(CMTimeSubtract(stamp,origin)));
}

bool dec_audio(void *ref, double start, double end, void *context, Sink sink, Issue *issue) {
    @autoreleasepool { @try {
        CT49DecodeMedia *src=(__bridge CT49DecodeMedia *)ref;
        AVAssetTrack *track=src.audio;
        CMTime origin=track.timeRange.start;
        CMAudioFormatDescriptionRef desc=(__bridge CMAudioFormatDescriptionRef)track.formatDescriptions.firstObject;
        const AudioStreamBasicDescription *fmt=desc ? CMAudioFormatDescriptionGetStreamBasicDescription(desc) : NULL;
        if (!fmt || !fmt->mChannelsPerFrame) return failure(issue,@"音轨没有有效的采样格式");
        int channels=fmt->mChannelsPerFrame;
        bool aac=src.aac;
        NSError *error=nil;
        AVAssetReader *reader=[[AVAssetReader alloc] initWithAsset:src.movie.asset error:&error];
        NSDictionary *format=@{AVFormatIDKey:@(kAudioFormatLinearPCM), AVLinearPCMBitDepthKey:@32,
            AVLinearPCMIsFloatKey:@YES, AVLinearPCMIsBigEndianKey:@NO, AVLinearPCMIsNonInterleaved:@NO};
        AVAssetReaderTrackOutput *output=[AVAssetReaderTrackOutput assetReaderTrackOutputWithTrack:track
            outputSettings:(aac ? nil : format)];
        if (![reader canAddOutput:output]) return failure(issue,error.localizedDescription ?: @"无法配置音频解码");
        [reader addOutput:output];
        reader.timeRange=CMTimeRangeFromTimeToTime(CMTimeMakeWithSeconds(start,600000000),
                                                   CMTimeMakeWithSeconds(end,600000000));
        if (![reader startReading]) return failure(issue,reader.error.localizedDescription ?: @"无法开始解码音频");
        AudioConverterRef converter=NULL;
        @try {
            CMSampleBufferRef packet;
            while ((packet=[output copyNextSampleBuffer])) {
                @autoreleasepool { @try {
                    if (aac && !converter) converter=openAAC(CMSampleBufferGetFormatDescription(packet));
                    bool ok=aac ? converter && addAAC(converter,packet,channels,origin,context,sink)
                                : addPacket(packet,channels,origin,context,sink);
                    if (!ok) return failure(issue,aac ? @"无法解码 AAC 音轨" : @"无法读取交错浮点采样");
                } @finally { CFRelease(packet); } }
            }
        } @finally {
            if (converter) AudioConverterDispose(converter);
        }
        if (reader.status!=AVAssetReaderStatusCompleted)
            return failure(issue,reader.error.localizedDescription ?: @"音频解码中断");
        return true;
    } @catch (NSException *e) { return failure(issue,e.reason); } }
}
#pragma clang diagnostic pop
