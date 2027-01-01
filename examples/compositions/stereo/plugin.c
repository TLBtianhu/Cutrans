#include "audio/Multitrack.h"

static CTV tone(CT *c, CTV row, CTAudioWindow w, int muted) {
    void *dst = NULL;
    CTV pcm = c->buffer(c, ct_pcm_size(w.frames, 2), &dst);
    if (!pcm || !dst || (uintptr_t)dst % sizeof(float)) return NULL;
    if (!muted) {
        const uint32_t hz = (uint32_t)c->number(c->get(row, "frequency"));
        const double level = c->number(c->get(row, "level"));
        const int side = !strcmp(c->text(c->get(row, "channel")), "右");
        if (2 * hz >= w.rate) return c->fail(c, "采样率必须大于测试频率的两倍");
        float *out = dst;
        // Integer Hz gives an exact one-second period, including negative frame indices.
        for (uint32_t i = 0; i < w.frames; ++i) {
            int64_t phase = ((w.first + i) % w.rate) * hz % w.rate;
            if (phase < 0) phase += w.rate;
            out[2 * i + side] = (float)(level * sin(6.283185307179586 * phase / w.rate));
        }
    }
    CTV audio = ct_audio_value(c, pcm, 2, 0);
    return audio ? ct_track_value(c, row, audio, "stereo") : NULL;
}

CTV ct_render(CT *c, CTV values) {
    CTAudioWindow w;
    CTV rows = c->get(values, "tracks");
    CTV keys = c->get(c->request, "trackKeys");
    CTV selected = ct_tracks_select(c, "/tracks", rows, keys), tracks = c->array(c);
    if (!ct_audio_window(c, c->request, &w) || !selected || !tracks)
        return c->fail(c, "采样区间或测试轨键无效");
    const int muted = (int)c->number(c->get(values, "mute"));
    for (size_t i = 0; i < c->count(selected); ++i) {
        CTV key = c->at(selected, i);
        CTV row = c->byKey(rows, c->text(key));
        if (!row) return c->fail(c, "未找到测试轨");
        CTV track = tone(c, row, w, muted);
        if (!track) return NULL;
        c->append(c, tracks, track);
    }
    CTV result = ct_multitrack_value(c, tracks, w, 1);
    return result ? result : c->fail(c, "测试轨格式无效");
}

CTV ct_play(CT *c, CTV projection) {
    CTAudioWindow w;
    if (!ct_audio_window(c, c->request, &w)) return c->fail(c, "播放区间无效");
    CTV mix = ct_multitrack_mix(c, projection, w, 2);
    return mix ? mix : c->fail(c, "需要可叠加的分轨投影");
}
