// Shared header-only helpers. Window indices are sample frames, never bytes.
#pragma once
#include "Cutrans.h"
#include <math.h>

typedef struct {
    int64_t first;
    uint32_t frames, rate;
} CTAudioWindow;

typedef struct {
    const float *samples;       // interleaved, borrowed
    CTAudioWindow window;
    uint32_t channels, latency; // latency is already compensated
} CTPCM;

static inline int ct_audio_uint(double n, uint32_t max) {
    return n >= 0 && n <= max && n == (uint32_t)n;
}

// Keep t * rate sufficiently small for a frame -> seconds -> frame round trip.
static inline int ct_audio_valid(CTAudioWindow w) {
    return w.frames && w.frames <= INT32_MAX && w.rate && w.rate <= INT32_MAX &&
           w.first >= -(INT64_C(1)<<51) && w.first <= (INT64_C(1)<<51) - w.frames;
}

static inline int ct_audio_window(CT *c, CTV request, CTAudioWindow *out) {
    CTV t=c->get(request,"t"), rate=c->get(request,"rate"), frames=c->get(request,"frames");
    if (!out || c->kind(t)!=CT_NUMBER || c->kind(rate)!=CT_NUMBER || c->kind(frames)!=CT_NUMBER)
        return 0;
    double r=c->number(rate), n=c->number(frames), first=round(c->number(t)*r);
    if (!ct_audio_uint(r,INT32_MAX) || !ct_audio_uint(n,INT32_MAX) ||
        !(fabs(first) <= 0x1p51)) return 0;
    CTAudioWindow w={(int64_t)first,(uint32_t)n,(uint32_t)r};
    if (!ct_audio_valid(w)) return 0;
    *out=w;
    return 1;
}

static inline int ct_audio_expand(CTAudioWindow w, uint32_t history, uint32_t ahead, CTAudioWindow *out) {
    if (!out || !ct_audio_valid(w) || (uint64_t)history+w.frames+ahead > INT32_MAX) return 0;
    w.first-=history;
    w.frames+=history+ahead;
    if (!ct_audio_valid(w)) return 0;
    *out=w;
    return 1;
}

// Explicitly choose any extra format fields on the returned request.
static inline CTV ct_audio_request(CT *c, CTAudioWindow w) {
    if (!ct_audio_valid(w)) return NULL;
    CTV q=c->object(c), t=c->num(c,(double)w.first/w.rate);
    CTV n=c->num(c,w.frames), rate=c->num(c,w.rate);
    if (!q || !t || !n || !rate) return NULL;
    c->put(c,q,"t",t);
    c->put(c,q,"frames",n);
    c->put(c,q,"rate",rate);
    return q;
}

static inline size_t ct_pcm_size(uint32_t frames, uint32_t channels) {
    if (!frames || !channels || frames > INT32_MAX || channels > INT32_MAX ||
        channels > PTRDIFF_MAX/sizeof(float)/frames) return 0;
    return (size_t)frames*channels*sizeof(float);
}

// Compare byte ranges without creating a past-end pointer or wrapping an address.
static inline int ct_pcm_disjoint(const void *a, size_t a_bytes, const void *b, size_t b_bytes) {
    uintptr_t x=(uintptr_t)a, y=(uintptr_t)b;
    return x<y ? y-x>=a_bytes : x-y>=b_bytes;
}

static inline int ct_pcm_finite(const float *p, size_t samples) {
    if (!p || (uintptr_t)p % sizeof(float)) return 0;
    for (size_t i=0;i<samples;++i) if (!isfinite(p[i])) return 0;
    return 1;
}

// Accept a ct.audio value or an individual multitrack row.
static inline int ct_pcm_read(CT *c, CTV audio, CTAudioWindow w, CTPCM *out) {
    CTV ch=c->get(audio,"channels"), lag=c->get(audio,"latency");
    if (!out || !ct_audio_valid(w) || c->kind(ch)!=CT_NUMBER || c->kind(lag)!=CT_NUMBER ||
        !ct_audio_uint(c->number(ch),INT32_MAX) || !ct_audio_uint(c->number(lag),UINT32_MAX)) return 0;
    uint32_t channels=(uint32_t)c->number(ch);
    size_t bytes=0, needed=ct_pcm_size(w.frames,channels);
    const void *p=c->data(c->get(audio,"pcm"),&bytes);
    if (!needed || !p || bytes!=needed) return 0;
    if ((uintptr_t)p % sizeof(float)) {
        void *copy=NULL;
        if (!c->buffer(c,bytes,&copy) || !copy || (uintptr_t)copy % sizeof(float)) return 0;
        memcpy(copy,p,bytes);
        p=copy;
    }
    if (!ct_pcm_finite((const float *)p,bytes/sizeof(float))) return 0;
    CTPCM view={(const float *)p,w,channels,(uint32_t)c->number(lag)};
    *out=view;
    return 1;
}

// Assemble a terminal audio value. Use ct_pcm_read to verify the window and data.
static inline CTV ct_audio_value(CT *c, CTV pcm, uint32_t channels, uint32_t latency) {
    if (c->kind(pcm)!=CT_BYTES || !channels || channels>INT32_MAX) return NULL;
    CTV v=c->object(c), ch=c->num(c,channels), lag=c->num(c,latency);
    if (!v || !ch || !lag) return NULL;
    c->put(c,v,"pcm",pcm);
    c->put(c,v,"channels",ch);
    c->put(c,v,"latency",lag);
    return v;
}
