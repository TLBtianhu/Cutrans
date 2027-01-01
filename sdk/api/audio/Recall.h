// Keep the window an effect chain looks back through. Playback moves forward
// by one block at a time, so almost all of a long history was read before.
// Header-only. The kept samples live in c->state and may vanish at any call.
#pragma once
#include "audio/PCM.h"
#include <stdlib.h>

#define CT_RECALL_TYPE "ct.audio.recall"

typedef struct {
    CTAudioWindow window; // what `samples` holds now
    uint32_t channels, latency;
    size_t offset, capacity; // in floats
    float *samples;
} CTRecall;

static inline void ct_recall_release(void *raw) {
    CTRecall *r=(CTRecall *)raw;
    free(r->samples);
    free(r);
}

// Read audio from composition `id` through `take`, which must answer any
// window with samples that do not depend on how the time was divided. `key`
// names one reader inside this composition. The view stays valid until the
// same key is read again in this call.
typedef int (*CTRecallRead)(CT *c, void *user, CTAudioWindow w, CTPCM *out);

static inline int ct_recall(CT *c, const char *key, CTAudioWindow w, CTRecallRead take, void *user, CTPCM *out) {
    CTV held=c->get(c->state,key);
    CTRecall *r=NULL;
    if (c->kind(held)==CT_RESOURCE) {
        r=(CTRecall *)c->handle(c,held,CT_RECALL_TYPE);
        if (!r) return 0;
    }
    int64_t end=w.first+w.frames;
    if (r && r->samples && r->window.rate==w.rate && w.first>=r->window.first && w.first<r->window.first+r->window.frames) {
        int64_t had=r->window.first+r->window.frames;
        if (end>had) {
            CTAudioWindow more={had,(uint32_t)(end-had),w.rate};
            CTPCM fresh;
            if (!take(c,user,more,&fresh)) return 0;
            if (fresh.channels!=r->channels || fresh.latency!=r->latency) goto whole;
            size_t used=(size_t)(had-w.first)*r->channels, add=(size_t)more.frames*r->channels;
            size_t skip=r->offset+(size_t)(w.first-r->window.first)*r->channels;
            if (skip+used+add>r->capacity) {
                // Room for two windows moves the samples once per window.
                size_t need=2*(used+add);
                if (need>r->capacity) {
                    float *next=(float *)malloc(need*sizeof(float));
                    if (!next) goto whole;
                    memcpy(next,r->samples+skip,used*sizeof(float));
                    free(r->samples);
                    r->samples=next;
                    r->capacity=need;
                } else memmove(r->samples,r->samples+skip,used*sizeof(float));
                skip=0;
            }
            memcpy(r->samples+skip+used,fresh.samples,add*sizeof(float));
            r->offset=skip;
            r->window=w;
        }
        CTPCM view={r->samples+r->offset+(size_t)(w.first-r->window.first)*r->channels,w,r->channels,r->latency};
        *out=view;
        return 1;
    }
whole:;
    CTPCM all;
    if (!take(c,user,w,&all)) return 0;
    *out=all;
    size_t n=(size_t)w.frames*all.channels;
    // Short windows cost less to read again than to keep.
    if (w.frames<4096 || n>(size_t)1<<26) return 1;
    if (!r) {
        r=(CTRecall *)calloc(1,sizeof(*r));
        if (!r) return 1;
        CTV value=c->resource(c,CT_RECALL_TYPE,r,2*n*sizeof(float),ct_recall_release,NULL);
        if (!value) {
            ct_recall_release(r);
            return 0;
        }
        c->put(c,c->state,key,value);
    }
    if (2*n>r->capacity) {
        float *next=(float *)malloc(2*n*sizeof(float));
        if (!next) return 1;
        free(r->samples);
        r->samples=next;
        r->capacity=2*n;
    }
    memcpy(r->samples,all.samples,n*sizeof(float));
    r->offset=0;
    r->window=w;
    r->channels=all.channels;
    r->latency=all.latency;
    out->samples=r->samples;
    return 1;
}

// The common case: a ct.audio composition.
static inline int ct_recall_audio(CT *c, void *user, CTAudioWindow w, CTPCM *out) {
    CTV request=ct_audio_request(c,w);
    CTV audio=request ? c->read(c,*(const uint64_t *)user,request) : NULL;
    return audio && ct_pcm_read(c,audio,w,out);
}
