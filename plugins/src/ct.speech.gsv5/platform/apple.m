// In-memory decode of a user recording or reference from a voice package.
#import <Foundation/Foundation.h>
#import <AudioToolbox/AudioToolbox.h>

static OSStatus readAudio(void *u,SInt64 p,UInt32 n,void *out,UInt32 *actual) {
    NSData *data = (__bridge NSData *)u;
    if (p<0) return paramErr;
    *actual = p>=data.length ? 0 : (UInt32)MIN(n,data.length-p);
    if (*actual) [data getBytes:out range:NSMakeRange(p,*actual)];
    return noErr;
}

static SInt64 audioSize(void *u) {
    return [(__bridge NSData *)u length];
}

// Decode arbitrary AudioToolbox input into the caller's mono float buffer.
// A full buffer is distinguished from EOF by the caller's extra sample.
int apple_decode(const void *bytes, size_t size, float *samples, uint32_t capacity, uint32_t *frames) {
    @autoreleasepool {
        __attribute__((objc_precise_lifetime)) NSData *data =
            [NSData dataWithBytesNoCopy:(void *)bytes length:size freeWhenDone:NO];
        AudioFileID file = NULL;
        ExtAudioFileRef reader = NULL;
        AudioStreamBasicDescription fmt = {48000,kAudioFormatLinearPCM,
            kAudioFormatFlagIsFloat|kAudioFormatFlagIsPacked,4,1,4,1,32,0};
        @try {
            if (AudioFileOpenWithCallbacks((__bridge void *)data, readAudio, NULL, audioSize, NULL, 0, &file) ||
                ExtAudioFileWrapAudioFileID(file, false, &reader) ||
                ExtAudioFileSetProperty(reader, kExtAudioFileProperty_ClientDataFormat, sizeof fmt, &fmt))
                return 0;
            *frames = 0;
            while (*frames < capacity) {
                UInt32 n = MIN(4096, capacity - *frames);
                AudioBufferList list = {1,{{1,n*4,samples + *frames}}};
                if (ExtAudioFileRead(reader, &n, &list)) return 0;
                if (!n) break;
                *frames += n;
            }
            return 1;
        } @catch (NSException *exception) { return 0; }
        @finally {
            if (reader) ExtAudioFileDispose(reader);
            if (file) AudioFileClose(file);
        }
    }
}
