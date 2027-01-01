#include "audio/PCM.h"

// The public projection holds the settings. Only the audio player synthesizes PCM.
CTV ct_render(CT *c, CTV values) {
    return c->clone(c, values);
}

CTV ct_play(CT *c, CTV settings) {
    CTAudioWindow w;
    if (!ct_audio_window(c, c->request, &w))
        return c->fail(c, "无效的取样时间或长度");

    const char *route = c->text(c->get(settings, "channel"));
    double frequency = c->number(c->get(settings, "frequency"));
    double level = c->number(c->get(settings, "level"));
    double duration = c->number(c->get(settings, "duration"));
    if (!route || frequency < 20 || frequency > 16000 || level < -60 || level > -12 ||
        duration < 50 || duration > 3000)
        return c->fail(c, "测试信号参数无效");
    if (frequency * 2 >= w.rate)
        return c->fail(c, "测试频率必须低于采样率的一半");

    int left = 1, right = 1;
    if (!strcmp(route, "仅左")) right = 0;
    else if (!strcmp(route, "仅右")) left = 0;
    else if (!strcmp(route, "左右反相")) right = -1;
    else if (strcmp(route, "双声道")) return c->fail(c, "未知的声道路由");

    size_t bytes = ct_pcm_size(w.frames, 2);
    void *data = NULL;
    CTV pcm = bytes ? c->buffer(c, bytes, &data) : NULL;
    if (!pcm || !data) return c->fail(c, "无法分配立体声缓冲区");

    const double radians = 6.283185307179586 * frequency / w.rate;
    const double peak = pow(10, level / 20);
    const int64_t length = (int64_t)round(duration * w.rate / 1000);
    const double ramp = w.rate * 0.005;
    for (uint32_t i = 0; i < w.frames; ++i) {
        const int64_t frame = w.first + i;
        if (frame < 0 || frame >= length) continue;
        double gain = fmin(1, fmin(frame, length - 1 - frame) / ramp);
        float sample = (float)(peak * gain * sin(radians * frame));
        float pair[2] = {sample * left, sample * right};
        memcpy((char *)data + i * sizeof pair, pair, sizeof pair);
    }
    return ct_audio_value(c, pcm, 2, 0);
}
