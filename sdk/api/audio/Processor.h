// Header-only protocol for a ct.processor resource. No link dependency.
#pragma once
#include "audio/PCM.h"
#include <stdlib.h>

#define CT_PROCESSOR_TYPE "ct.processor"
enum { CT_SIDE_NONE, CT_SIDE_OPTIONAL, CT_SIDE_REQUIRED };

typedef struct CTProcessor CTProcessor;
typedef struct {
    CTPCM input, sidechain; // same extended window; NULL sidechain.samples when absent
    CTAudioWindow window;   // requested output, inside input.window
    float *output;          // write window.frames * input.channels floats
} CTProcessorBlock;

struct CTProcessor {
    uint32_t abi, size;     // CT_ABI_VERSION, sizeof(CTProcessor)
    uint32_t rate;          // descriptor built for this sample rate
    uint32_t channels;      // 0: any input channel count. Output always preserves it.
    uint32_t history;       // input frames before the output window
    uint32_t latency;       // future input frames after the output window
    uint32_t sidechain;     // CT_SIDE_*
    uint32_t side_channels; // 0: any when connected
    int (*process)(const CTProcessor *self, const CTProcessorBlock *block); // 1: success
};

typedef struct {
    const CTProcessor *processor; // borrowed for this render only
    int bypass;                  // if nonzero, no descriptor or sidechain required
    CTPCM sidechain;             // exact input window for THIS slot
} CTProcessorSlot;

static inline int ct_processor_valid(const CTProcessor *p) {
    return p && p->abi==CT_ABI_VERSION && p->size==sizeof(CTProcessor) &&
           p->rate && p->rate<=INT32_MAX && p->channels<=INT32_MAX &&
           (uint64_t)p->history+p->latency<INT32_MAX &&
           p->sidechain<=CT_SIDE_REQUIRED && p->side_channels<=INT32_MAX &&
           (p->sidechain!=CT_SIDE_NONE || !p->side_channels) && p->process;
}

// On failure, ownership stays with the caller. p must live until release.
static inline CTV ct_processor_publish(CT *c, CTProcessor *p, size_t cost, void (*release)(void *)) {
    if (!ct_processor_valid(p) || cost<sizeof(*p)) return NULL;
    return c->resource(c,CT_PROCESSOR_TYPE,p,cost,release,NULL);
}

static inline const CTProcessor *ct_processor_handle(CT *c, CTV resource) {
    if (c->kind(resource)!=CT_RESOURCE) return NULL;
    void *raw=c->handle(c,resource,CT_PROCESSOR_TYPE);
    if (!raw || (uintptr_t)raw % sizeof(void *)) return NULL;
    const CTProcessor *p=(const CTProcessor *)raw;
    return ct_processor_valid(p) ? p : NULL;
}

static inline const CTProcessor *ct_processor_read(CT *c, uint64_t id) {
    if (!id) return NULL;
    CTV v=c->read(c,id,NULL);
    return v ? ct_processor_handle(c,v) : NULL;
}

// Plan backwards. The main input passes through all stages. A side input joins
// at one stage and must not pay for any earlier stage's history or lookahead.
// stages (optional) points to count entries. Bypassed entries have zero frames.
static inline int ct_chain_plan(const CTProcessorSlot *slots, size_t count,
                                CTAudioWindow target, CTAudioWindow *input, CTAudioWindow *stages) {
    if ((!slots && count) || !input || !ct_audio_valid(target)) return 0;
    uint32_t channels=0;
    for (size_t i=count;i>0;) {
        --i;
        if (slots[i].bypass) {
            if (stages) stages[i]=(CTAudioWindow){0,0,0};
            continue;
        }
        const CTProcessor *p=slots[i].processor;
        if (!ct_processor_valid(p) || p->rate!=target.rate ||
            (channels && p->channels && channels!=p->channels) ||
            !ct_audio_expand(target,p->history,p->latency,&target)) return 0;
        if (p->channels) channels=p->channels;
        if (stages) stages[i]=target;
    }
    *input=target;
    return 1;
}

static inline int ct_chain_input(CTPCM v, CTAudioWindow w) {
    size_t bytes=ct_pcm_size(w.frames,v.channels);
    return v.window.first==w.first && v.window.frames==w.frames && v.window.rate==w.rate &&
           bytes && ct_pcm_finite(v.samples,bytes/sizeof(float));
}

// The writable result must not overlap any input. Discard it on failure.
// At most two temporary blocks, independent of chain length. No retained state.
static inline int ct_chain_process(const CTProcessorSlot *slots, size_t count, CTAudioWindow target,
                                   CTPCM input, float *result, size_t bytes, uint32_t *latency) {
    CTAudioWindow extended;
    if (!latency || !result || (uintptr_t)result % sizeof(float) ||
        bytes!=ct_pcm_size(target.frames,input.channels) ||
        !ct_chain_plan(slots,count,target,&extended,NULL) || !ct_chain_input(input,extended) ||
        !ct_pcm_disjoint(result,bytes,input.samples,ct_pcm_size(extended.frames,input.channels))) return 0;
    size_t active=0;
    uint32_t lag=input.latency;
    CTAudioWindow stage=extended;
    for (size_t i=0;i<count;++i) {
        if (slots[i].bypass) continue;
        ++active;
        const CTProcessor *p=slots[i].processor;
        if (p->channels && p->channels!=input.channels) return 0;
        CTPCM side=slots[i].sidechain;
        if (side.samples) {
            if (p->sidechain==CT_SIDE_NONE || (p->side_channels && p->side_channels!=side.channels) ||
                !ct_chain_input(side,stage) ||
                !ct_pcm_disjoint(result,bytes,side.samples,ct_pcm_size(stage.frames,side.channels))) return 0;
            if (side.latency>lag) lag=side.latency;
        } else if (p->sidechain==CT_SIDE_REQUIRED) return 0;
        if (p->latency>UINT32_MAX-lag) return 0;
        lag+=p->latency;
        stage.first+=p->history;
        stage.frames-=p->history+p->latency;
    }
    if (!active) {
        memcpy(result,input.samples,bytes);
        *latency=input.latency;
        return 1;
    }

    float *scratch[2]={NULL,NULL};
    size_t step=0;
    int ok=0;
    for (size_t i=0;i<count;++i) {
        if (slots[i].bypass) continue;
        const CTProcessor *p=slots[i].processor;
        CTPCM side=slots[i].sidechain;
        CTAudioWindow w=input.window;
        w.first+=p->history;
        w.frames-=p->history+p->latency;
        size_t size=ct_pcm_size(w.frames,input.channels);
        float *out=result;
        if (step+1<active) {
            // Subsequent windows can only shrink.
            float **tmp=&scratch[step%2];
            if (!*tmp) *tmp=(float *)malloc(size);
            if (!*tmp) goto done;
            out=*tmp;
        }
        // A callback must fill every sample. Do not pass uninitialized data on.
        for (size_t j=0;j<size/sizeof(float);++j) out[j]=NAN;
        CTProcessorBlock block={input,side,w,out};
        if (p->process(p,&block)!=1 || !ct_pcm_finite(out,size/sizeof(float))) goto done;
        if (side.samples && side.latency>input.latency) input.latency=side.latency;
        input.latency+=p->latency;
        input.window=w;
        input.samples=out;
        ++step;
    }
    *latency=lag;
    ok=1;
done:
    free(scratch[0]);
    free(scratch[1]);
    return ok;
}

// Convenience adapter returning ct.audio. Converts no channel layouts.
static inline CTV ct_chain_audio(CT *c, const CTProcessorSlot *slots, size_t count,
                                 CTAudioWindow target, CTPCM input) {
    size_t bytes=ct_pcm_size(target.frames,input.channels);
    if (!bytes || !ct_audio_valid(target)) return NULL;
    void *result=NULL;
    CTV pcm=c->buffer(c,bytes,&result);
    uint32_t lag;
    if (!pcm || !ct_chain_process(slots,count,target,input,(float *)result,bytes,&lag)) return NULL;
    return ct_audio_value(c,pcm,input.channels,lag);
}
