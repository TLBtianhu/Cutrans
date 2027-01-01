#include "audio/PCM.h"
#include "quietspan.c"

#include <stdio.h>
#ifdef QS_PROFILE
#include <time.h>
static uint64_t nano(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec*1000000000 + t.tv_nsec;
}
#endif

#define STREAM_TYPE "quietspan.expand.stream"
typedef struct {
    uint64_t source;
    unsigned rate;
    QuietSpan *engine;
} Stream;

#include "checkpoint.h"

static void release_stream(void *ptr) {
    Stream *s = ptr;
    qs_destroy(s->engine);
    free(s);
}

static Stream *stream(CT *c, uint64_t source, unsigned rate, unsigned channels, QsSettings p) {
    CTV previous = c->get(c->state, "stream");
    if (previous) {
        Stream *s = c->handle(c, previous, STREAM_TYPE);
        if (!s) return NULL;
        if (s->source == source && s->rate == rate && s->engine->channels == channels &&
            !memcmp(&s->engine->settings, &p, sizeof p)) return s;
    }
    Stream *s = calloc(1, sizeof *s);
    if (!s) return NULL;
    s->source = source;
    s->rate = rate;
    QuietSpan *q = s->engine = qs_create(rate, channels, p);
    if (!q) { free(s); return NULL; }
    size_t cost = sizeof *s + sizeof *q + q->window * sizeof *q->history +
                  (q->hold + 1) * sizeof *q->queue;
    CTV value = c->resource(c, STREAM_TYPE, s, cost, release_stream, NULL);
    if (!value) { release_stream(s); return NULL; }
    c->put(c, c->state, "stream", value);
    return s;
}

static int take(CT *c, uint64_t source, CTAudioWindow w, CTPCM *audio) {
    CTV req = ct_audio_request(c, w);
    return req && ct_pcm_read(c, c->read(c, source, req), w, audio);
}

/* The detector has an infinite impulse response. Replay missing frames instead
   of guessing how many seconds of history would give the same gain. */
static int restore(CT *c, const char *key, Stream *s, int64_t first, int *publish) {
    QuietSpan *q = s->engine;
    uint64_t found = 0;
    CTV saved = first ? c->restore(c, key, (uint64_t)first, &found) : NULL;
    /* While a graph is still evaluating, the preceding block may not have
       published its dependency trace. Keep that fast path instance-local. */
    if (first && (uint64_t)first == qs_meter(q).frames && (!saved || found < (uint64_t)first)) {
        *publish = 0;
        c->ephemeral(c);
        return 1;
    }
    int64_t cursor = 0;
    if (saved && found <= (uint64_t)first && load(c, saved, s, found)) cursor = (int64_t)found;
    else qs_reset(q);
    if (cursor == first) return 1;
    float discard[2048 * 2];
    while (cursor < first) {
        uint32_t count = first-cursor > 65536 ? 65536 : (uint32_t)(first-cursor);
        CTAudioWindow w = {cursor, count, s->rate};
        CTPCM a;
        if (!take(c, s->source, w, &a) || a.channels != q->channels) return 0;
        for (unsigned i = 0; i < count; i += 2048)
            qs_process(q, a.samples + i*a.channels, discard, count-i > 2048 ? 2048 : count-i);
        cursor += count;
        if (!save(c, key, s)) return 0;
    }
    return 1;
}

CTV ct_render(CT *c, CTV values) {
    CTAudioWindow w;
    if (!ct_audio_window(c, c->request, &w) || w.rate < 8000 || w.rate > 192000)
        return c->fail(c, "QuietSpan 仅支持 8–192 kHz 音频窗口");
    uint64_t source = (uint64_t)c->number(c->get(values, "source"));
    void *out = NULL;
    if (!source) {
        CTV silence = c->buffer(c, ct_pcm_size(w.frames, 2), &out);
        return silence && out ? ct_audio_value(c, silence, 2, 0) : NULL;
    }
    CTPCM input;
    if (!take(c, source, w, &input) || input.channels > 2)
        return c->fail(c, "QuietSpan 需要单声道或立体声 PCM");
    CTV pcm = c->buffer(c, ct_pcm_size(w.frames, input.channels), &out);
    if (!pcm || !out) return NULL;
    int64_t first = w.first < 0 ? 0 : w.first;
    if (first < w.first + w.frames) {
        unsigned skip = (unsigned)(first - w.first);
        #define PARAM(k) c->number(c->get(values, k))
        QsSettings p = {PARAM("threshold"), PARAM("ratio"), PARAM("range"), PARAM("hold"),
                        PARAM("attack"), PARAM("release"), PARAM("highpass")};
        #undef PARAM
        Stream *s = stream(c, source, w.rate, input.channels, p);
        char key[96];
        int n = snprintf(key, sizeof key, "quietspan/v1/%u/%u/%llu", w.rate,
                         input.channels, (unsigned long long)source);
        int publish = 1;
        if (!s || n < 1 || (size_t)n >= sizeof key || !restore(c, key, s, first, &publish))
            return c->fail(c, "QuietSpan 无法恢复检测历史，请检查来源与声道数");
        #ifdef QS_PROFILE
        uint64_t elapsed = 0;
        #endif
        for (uint32_t i = skip; i < w.frames;) {
            uint32_t count = w.frames-i > 65536 ? 65536 : w.frames-i;
            size_t offset = (size_t)i * input.channels;
            #ifdef QS_PROFILE
            uint64_t begin = nano();
            #endif
            qs_process(s->engine, input.samples + offset, (float *)out + offset, count);
            #ifdef QS_PROFILE
            elapsed += nano()-begin;
            #endif
            if (publish && !save(c, key, s)) return NULL;
            i += count;
        }
        #ifdef QS_PROFILE
        fprintf(stderr, "qs.ns %u %llu\n", w.frames - skip, (unsigned long long)elapsed);
        #endif
    }
    return ct_audio_value(c, pcm, input.channels, input.latency);
}
