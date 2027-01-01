// macOS in-memory speech and sample decoding. The caller owns the request,
// progress callback, output allocation and the lifetime of the returned take.
#import <AVFoundation/AVFoundation.h>
#import <AudioToolbox/AudioToolbox.h>
#import <ApplicationServices/ApplicationServices.h>
#include <unistd.h>
#include <math.h>
#include <string.h>

typedef struct {
    const void *owner;
    const char *name, *identifier;
    const uint8_t *samples;
    size_t size;
} AppleTake;
typedef int (*Poll)(void *);

static AVSpeechSynthesisVoice *chooseVoice(NSString *language, NSString *name) {
    if (!language.length) return nil;
    if (!name.length) {
        AVSpeechSynthesisVoice *v = [AVSpeechSynthesisVoice voiceWithLanguage:language];
        if (v && [v.language caseInsensitiveCompare:language] == NSOrderedSame) return v;
    }
    for (AVSpeechSynthesisVoice *v in AVSpeechSynthesisVoice.speechVoices) {
        if ([v.language caseInsensitiveCompare:language] != NSOrderedSame) continue;
        if (!name.length || [v.identifier isEqualToString:name] ||
            [v.identifier.pathExtension caseInsensitiveCompare:name] == NSOrderedSame ||
            [v.name caseInsensitiveCompare:name] == NSOrderedSame) return v;
    }
    return nil;
}

// Speech Synthesis Manager writes straight to an in-memory AudioFile. It can
// finish on the job thread even when an isolated MCP host has no main run loop.
enum { rateHz = 22050, maxSeconds = 600, maxFile = maxSeconds*rateHz*2+65536 };

static OSStatus readAudio(void *u,SInt64 p,UInt32 n,void *out,UInt32 *actual) {
    NSData *data = (__bridge NSData *)u;
    if (p<0) return paramErr;
    *actual = p>=data.length ? 0 : (UInt32)MIN(n,data.length-p);
    if (*actual) [data getBytes:out range:NSMakeRange(p,*actual)];
    return noErr;
}

static OSStatus writeAudio(void *u,SInt64 p,UInt32 n,const void *in,UInt32 *actual) {
    NSMutableData *data = (__bridge NSMutableData *)u;
    if (p<0 || p>maxFile || n>maxFile-p) return paramErr;
    if (p+n>data.length) data.length = p+n;
    if (n) [data replaceBytesInRange:NSMakeRange(p,n) withBytes:in];
    *actual = n;
    return noErr;
}

static SInt64 audioSize(void *u) {
    return [(__bridge NSData *)u length];
}

static OSStatus resizeAudio(void *u,SInt64 n) {
    if (n<0 || n>maxFile) return paramErr;
    [(__bridge NSMutableData *)u setLength:n];
    return noErr;
}

// macOS deprecated these C calls in favour of AVSpeechSynthesizer, whose
// completion callbacks need a running main loop in the host process.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
static BOOL voiceSpec(AVSpeechSynthesisVoice *voice,VoiceSpec *spec) {
    NSString *region = [NSLocale.currentLocale localizedStringForLocaleIdentifier:voice.language];
    NSString *name = [NSString stringWithFormat:@"%@ (%@)",voice.name,region];
    short count = 0;
    if (CountVoices(&count)) return NO;
    for (int i=1; i<=count; ++i) {
        VoiceDescription desc = {0};
        if (GetIndVoice(i,spec) || GetVoiceDescription(spec,&desc,sizeof(desc))) continue;
        NSString *candidate = [[NSString alloc] initWithBytes:desc.name+1 length:desc.name[0]
                                                    encoding:NSUTF8StringEncoding];
        if ([candidate isEqualToString:name] || [candidate isEqualToString:voice.name]) return YES;
    }
    return NO;
}

static id property(SpeechChannel channel,CFStringRef key) {
    CFTypeRef result = NULL;
    if (CopySpeechProperty(channel,key,&result)) return nil;
    return CFBridgingRelease(result);
}

static const char *writeVoice(AVSpeechSynthesisVoice *voice, NSString *line, double ratio,
                              double speedRatio, Poll poll, void *user, AppleTake *out) {
    VoiceSpec spec;
    if (!voiceSpec(voice,&spec)) {
        return "系统配音引擎找不到该音色，请选择其他本机音色";
    }
    __attribute__((objc_precise_lifetime)) NSMutableData *bytes = [NSMutableData data];
    AudioStreamBasicDescription format = {rateHz,kAudioFormatLinearPCM,
        kAudioFormatFlagIsSignedInteger|kAudioFormatFlagIsPacked,2,1,2,1,16,0};
    AudioFileID file = NULL;
    ExtAudioFileRef stream = NULL;
    SpeechChannel channel = NULL;
    @try {
        if (AudioFileInitializeWithCallbacks((__bridge void *)bytes,readAudio,writeAudio,audioSize,
                resizeAudio,kAudioFileWAVEType,&format,0,&file) ||
            ExtAudioFileWrapAudioFileID(file,true,&stream) || NewSpeechChannel(&spec,&channel) ||
            SetSpeechProperty(channel,kSpeechOutputToExtAudioFileProperty,
                              (__bridge CFTypeRef)@((intptr_t)stream))) {
            return "无法打开内存配音通道";
        }
        stream = NULL; // The speech channel now disposes the wrapper. We still own file.
        NSNumber *base = property(channel,kSpeechPitchBaseProperty);
        NSNumber *speed = property(channel,kSpeechRateProperty);
        NSNumber *pitch = @(base.doubleValue+12*log2(ratio));
        NSNumber *rate = @(speed.doubleValue*speedRatio);
        // Prevent the speech engine interpreting user text as inline commands.
        NSString *text = [line stringByReplacingOccurrencesOfString:@"[" withString:@"［"];
        if (!base || !speed ||
            SetSpeechProperty(channel,kSpeechPitchBaseProperty,(__bridge CFTypeRef)pitch) ||
            SetSpeechProperty(channel,kSpeechRateProperty,(__bridge CFTypeRef)rate) ||
            SpeakCFString(channel,(__bridge CFStringRef)text,NULL)) {
            return "本机音色无法使用这些参数生成配音";
        }
        for (int tick=0; ; ++tick) {
            @autoreleasepool {
                NSDictionary *status = property(channel,kSpeechStatusProperty);
                NSNumber *busy = status[(__bridge NSString *)kSpeechStatusOutputBusy];
                if (!busy || tick>=1200 || !poll(user)) {
                    StopSpeech(channel);
                    return !busy ? "无法获取配音进度" :
                           tick>=1200 ? "单段配音耗时过长，请拆分台词" : "已取消生成配音";
                }
                if (!busy.boolValue) break;
                usleep(25000);
            }
        }
        DisposeSpeechChannel(channel);
        channel = NULL;
        SInt64 offset = 0;
        UInt64 size = 0;
        UInt32 n = sizeof(size);
        if (AudioFileGetProperty(file,kAudioFilePropertyDataOffset,&n,&offset) ||
            AudioFileGetProperty(file,kAudioFilePropertyAudioDataByteCount,&n,&size) ||
            !size || size%2 || size>maxSeconds*rateHz*2 || offset<0 ||
            offset>bytes.length || size>bytes.length-offset) {
            return "配音未返回有效音频，或单段超过 600 秒";
        }
        // Finalize the container before borrowing its backing storage.
        // NSString.UTF8String may be temporary even if the string survives.
        AudioFileClose(file);
        file = NULL;
        __attribute__((objc_precise_lifetime)) NSString *voiceName = voice.name;
        __attribute__((objc_precise_lifetime)) NSString *voiceID = voice.identifier;
        const char *name = voiceName.UTF8String;
        const char *ident = voiceID.UTF8String;
        if (!name || !ident || offset>bytes.length || size>bytes.length-offset)
            return "本机配音失败";
        NSData *title = [NSData dataWithBytes:name length:strlen(name)+1];
        NSData *key = [NSData dataWithBytes:ident length:strlen(ident)+1];
        out->owner = CFBridgingRetain(@[bytes, title, key]);
        out->name = title.bytes;
        out->identifier = key.bytes;
        out->samples = (const uint8_t *)bytes.bytes + offset;
        out->size = size;
        return NULL;
    } @finally {
        if (channel) DisposeSpeechChannel(channel);
        if (stream) ExtAudioFileDispose(stream);
        if (file) AudioFileClose(file);
    }
}
#pragma clang diagnostic pop

const char *apple_voice(const char *lang, const char *speaker, const char *line, double pitch, double speed,
                        Poll poll, void *user, AppleTake *out) {
    @autoreleasepool {
        @try {
            AVSpeechSynthesisVoice *voice = chooseVoice(@(lang), @(speaker));
            if (!voice) return "";
            return writeVoice(voice, @(line), pitch, speed, poll, user, out);
        } @catch (NSException *exception) { return "本机配音失败"; }
    }
}

void apple_take_release(AppleTake *take) {
    if (take->owner) CFRelease(take->owner);
    take->owner = NULL;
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
