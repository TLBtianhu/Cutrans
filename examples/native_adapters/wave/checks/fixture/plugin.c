#include "audio/PCM.h"

CTV ct_render(CT *c, CTV values) {
    if (c->number(c->get(values, "transient"))) c->ephemeral(c);
    CTAudioWindow w;
    if (!ct_audio_window(c, c->request, &w) || w.rate != 48000)
        return c->fail(c, "Test fixture requires 48 kHz");
    CTV asset = c->asset(c, (uint64_t)c->number(c->get(values, "file")));
    size_t bytes;
    const char *data = c->data(asset, &bytes);
    if (!data || bytes % 8) return c->fail(c, "Bad test input");
    void *out = NULL;
    CTV pcm = c->buffer(c, ct_pcm_size(w.frames, 2), &out);
    if (!pcm || !out) return NULL;
    int64_t lo = w.first > 0 ? w.first : 0, hi = w.first + w.frames;
    if (hi > (int64_t)(bytes/8)) hi = (int64_t)(bytes/8);
    if (hi > lo) memcpy((char *)out + (lo-w.first)*8, data + lo*8, (hi-lo)*8);
    return ct_audio_value(c, pcm, 2, 0);
}
