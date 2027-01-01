#include "audio/PCM.h"

CTV ct_render(CT *c, CTV values) {
    CTAudioWindow w;
    uint64_t source = (uint64_t)c->number(c->get(values, "source"));
    uint32_t block = (uint32_t)c->number(c->get(values, "block"));
    CTV asset = c->asset(c, (uint64_t)c->number(c->get(values, "reference")));
    size_t bytes;
    const char *data = c->data(asset, &bytes);
    if (!ct_audio_window(c, c->request, &w) || w.rate != 48000 || !data || bytes % 8)
        return c->fail(c, "Bad reference");
    int64_t mismatches = 0;
    const char silence[8] = {0};
    for (uint32_t i = 0; i < w.frames; i += block) {
        CTAudioWindow q = {w.first+i, w.frames-i < block ? w.frames-i : block, w.rate};
        CTV req = ct_audio_request(c, q);
        CTPCM a;
        if (!req || !ct_pcm_read(c, c->read(c, source, req), q, &a) ||
            a.channels != 2 || a.latency) return c->fail(c, "Bad upstream");
        for (uint32_t j = 0; j < q.frames; ++j) {
            int64_t pos = q.first + j;
            const char *expected = pos >= 0 && pos < (int64_t)(bytes/8) ? data+pos*8 : silence;
            if (memcmp(a.samples + 2*j, expected, 8)) ++mismatches;
        }
    }
    CTV r = c->object(c);
    c->put(c, r, "differentFrames", c->num(c, (double)mismatches));
    return r;
}
