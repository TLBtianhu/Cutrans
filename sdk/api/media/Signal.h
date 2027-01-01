// ct.av requests and results. A missing signal requests both components.
#pragma once
#include "Cutrans.h"

enum { CT_AV_AUDIO = 1, CT_AV_IMAGE = 2, CT_AV_BOTH = CT_AV_AUDIO | CT_AV_IMAGE };

static inline int ct_av_signal(CT *c, CTV request) {
    CTV field = c->get(request, "signal");
    if (!field) return CT_AV_BOTH;
    const char *name = c->text(field);
    if (!name) return 0;
    if (!strcmp(name, "audio")) return CT_AV_AUDIO;
    if (!strcmp(name, "image")) return CT_AV_IMAGE;
    return !strcmp(name, "both") ? CT_AV_BOTH : 0;
}

// The caller supplies an unpublished request object.
static inline int ct_av_select(CT *c, CTV request, int signal) {
    if (!request || signal < CT_AV_AUDIO || signal > CT_AV_BOTH) return 0;
    CTV field = c->str(c, signal == CT_AV_AUDIO ? "audio" : signal == CT_AV_IMAGE ? "image" : "both");
    if (!field) return 0;
    c->put(c, request, "signal", field);
    return 1;
}

static inline CTV ct_av_value(CT *c, CTV image, CTV audio) {
    if (!image && !audio) return NULL;
    CTV result = c->object(c);
    if (!result) return NULL;
    if (image) c->put(c, result, "image", image);
    if (audio) c->put(c, result, "audio", audio);
    return result;
}
