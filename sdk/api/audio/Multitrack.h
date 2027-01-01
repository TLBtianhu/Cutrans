// ct.multitrack declares the format. Link it to use the non-inline mix functions.
#pragma once
#include "audio/PCM.h"

#ifdef __cplusplus
extern "C" {
#endif

// dst += gain * map * src. NULL map: same layout, mono <-> stereo.
// Non-NULL map: one row of src_channels coefficients per output channel.
// Buffers must not overlap. Return 0 on error and discard the destination.
int ct_mix_add(float *dst, uint32_t dst_channels, const float *src, uint32_t src_channels,
               uint32_t frames, float gain, const float *map);

// Same operation, restricted to the intersection of the two sample windows.
int ct_mix_aligned(float *dst, CTAudioWindow window, uint32_t channels, CTPCM src,
                   float gain, const float *map);

#ifdef __cplusplus
}
#endif

// Check requests against either the publisher's identity rows or its catalog.
static inline int ct_track_keys_valid(CT *c, CTV rows, CTV keys) {
    if (c->kind(rows)!=CT_ARRAY || c->kind(keys)!=CT_ARRAY) return 0;
    for (size_t i=0;i<c->count(keys);++i) {
        const char *key=c->text(c->at(keys,i));
        if (!key || !*key || !c->byKey(rows,key)) return 0;
        for (size_t j=0;j<i;++j)
            if (!strcmp(key,c->text(c->at(keys,j)))) return 0;
    }
    return 1;
}

// A producer iterates the selected ids and calls byKey for each row.
// Scanning rows with at() would depend on unrelated tracks' positions.
static inline CTV ct_tracks_select(CT *c, const char *path, CTV rows, CTV keys) {
    if (!path || !ct_track_keys_valid(c,rows,keys)) return NULL;
    CTV query=c->object(c);
    if (!query) return NULL;
    c->put(c,query,"keys",keys);
    CTV ids=c->selectKeys(c,path,query);
    return c->kind(ids)==CT_ARRAY &&
        c->count(ids)==(c->count(keys) ? c->count(keys) : c->count(rows)) ? ids : NULL;
}

// For an already materialized projection or catalog.
static inline int ct_track_requested(CT *c, CTV keys, CTV id) {
    const char *s=c->text(id);
    if (!s || !*s || c->kind(keys)!=CT_ARRAY) return 0;
    if (!c->count(keys)) return 1;
    for (size_t i=0;i<c->count(keys);++i) {
        const char *k=c->text(c->at(keys,i));
        if (k && !strcmp(s,k)) return 1;
    }
    return 0;
}

// Attach the stable id and name from a catalog/logic row to a ct.audio value.
static inline CTV ct_track_value(CT *c, CTV row, CTV audio, const char *layout) {
    CTV id=c->get(row,"$id"), name=c->get(row,"name");
    if (!layout || !*layout || !c->text(id) || !c->text(name) || c->kind(audio)!=CT_OBJECT) return NULL;
    CTV v=c->clone(c,audio), channels=c->str(c,layout);
    if (!v || !channels) return NULL;
    c->put(c,v,"$id",id);
    c->put(c,v,"name",name);
    c->put(c,v,"layout",channels);
    return v;
}

// Compute the parallel latency and reject invalid or duplicate tracks.
static inline int ct_tracks_check(CT *c, CTV tracks, CTAudioWindow w, int additive, uint32_t *latency) {
    if (!latency || !ct_audio_valid(w) || c->kind(tracks)!=CT_ARRAY) return 0;
    uint32_t lag=0;
    const char *common=NULL;
    uint32_t channels=0;
    size_t count=c->count(tracks);
    for (size_t i=0;i<count;++i) {
        CTV row=c->at(tracks,i), key=c->get(row,"$id");
        const char *id=c->text(key), *layout=c->text(c->get(row,"layout"));
        CTPCM pcm;
        if (!id || !*id || strlen(id)>64 ||
            id[strspn(id,"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")] ||
            ct_index(c,tracks,key)!=(ptrdiff_t)i || !c->text(c->get(row,"name")) ||
            !layout || !*layout || !ct_pcm_read(c,row,w,&pcm)) return 0;
        if ((!strcmp(layout,"mono") && pcm.channels!=1) ||
            (!strcmp(layout,"stereo") && pcm.channels!=2)) return 0;
        if (additive && common && (channels!=pcm.channels || strcmp(common,layout))) return 0;
        common=layout;
        channels=pcm.channels;
        if (pcm.latency>lag) lag=pcm.latency;
    }
    *latency=lag;
    return 1;
}

static inline CTV ct_multitrack_value(CT *c, CTV tracks, CTAudioWindow w, int additive) {
    uint32_t lag;
    if (!ct_tracks_check(c,tracks,w,additive,&lag)) return NULL;
    CTV v=c->object(c), flag=c->boolean(c,additive!=0), latency=c->num(c,lag);
    if (!v || !flag || !latency) return NULL;
    c->put(c,v,"tracks",tracks);
    c->put(c,v,"additive",flag);
    c->put(c,v,"latency",latency);
    return v;
}

static inline int ct_multitrack_valid(CT *c, CTV projection, CTAudioWindow w) {
    CTV tracks=c->get(projection,"tracks"), additive=c->get(projection,"additive");
    CTV latency=c->get(projection,"latency");
    uint32_t lag;
    return c->kind(additive)==CT_BOOL && c->kind(latency)==CT_NUMBER &&
           ct_tracks_check(c,tracks,w,c->number(additive)!=0,&lag) && c->number(latency)==lag;
}

// Read exactly the requested keys in public catalog order. An empty array
// requests every track. A missing key or malformed response fails closed.
static inline CTV ct_multitrack_read(CT *c, uint64_t source, CTAudioWindow w, CTV keys) {
    if (!source || c->kind(keys)!=CT_ARRAY) return NULL;
    CTV q=ct_audio_request(c,w), filter=c->object(c);
    if (!q || !filter) return NULL;
    c->put(c,filter,"keys",keys);
    CTV catalog=c->catalogQuery(c,source,"tracks",filter);
    if (!catalog || !ct_track_keys_valid(c,catalog,keys) ||
        (c->count(keys) && c->count(keys)!=c->count(catalog))) return NULL;
    c->put(c,q,"trackKeys",keys);
    CTV value=c->read(c,source,q);
    if (!value || !ct_multitrack_valid(c,value,w)) return NULL;
    CTV tracks=c->get(value,"tracks");
    if (c->count(catalog)!=c->count(tracks)) return NULL;
    for (size_t i=0;i<c->count(tracks);++i) {
        CTV ref=c->at(catalog,i), track=c->at(tracks,i);
        const char *id=c->text(c->get(ref,"$id")), *name=c->text(c->get(ref,"name"));
        if (!id || !name || strcmp(id,c->text(c->get(track,"$id"))) ||
            strcmp(name,c->text(c->get(track,"name")))) return NULL;
    }
    return value;
}

// Sum only independent contributions. Empty sets return silence at the chosen width.
static inline CTV ct_multitrack_mix(CT *c, CTV projection, CTAudioWindow w, uint32_t channels) {
    size_t bytes=ct_pcm_size(w.frames,channels);
    if (!bytes || !ct_multitrack_valid(c,projection,w) ||
        !c->number(c->get(projection,"additive"))) return NULL;
    void *dst=NULL;
    CTV pcm=c->buffer(c,bytes,&dst);
    if (!pcm || !dst || (uintptr_t)dst % sizeof(float)) return NULL;
    CTV tracks=c->get(projection,"tracks");
    size_t count=c->count(tracks);
    for (size_t i=0;i<count;++i) {
        CTV row=c->at(tracks,i);
        const char *layout=c->text(c->get(row,"layout"));
        CTPCM src;
        if (!ct_pcm_read(c,row,w,&src) ||
            (channels!=src.channels && strcmp(layout,"mono") && strcmp(layout,"stereo")) ||
            !ct_mix_add((float *)dst,channels,src.samples,src.channels,w.frames,1,NULL)) return NULL;
    }
    return ct_audio_value(c,pcm,channels,(uint32_t)c->number(c->get(projection,"latency")));
}
