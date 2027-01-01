// Deterministic sustained 200 Hz test vowel. No files, oscillating score or recording.
#include "audio/PCM.h"

CTV ct_render(CT *c, CTV values) {
    (void)values;
    CTAudioWindow w;
    if (!ct_audio_window(c,c->request,&w)) return c->fail(c,"测试元音取样范围无效");
    void *dst=NULL;
    CTV pcm=c->buffer(c,ct_pcm_size(w.frames,1),&dst);
    if (!pcm || !dst) return c->fail(c,"无法分配元音缓冲区");
    for (uint32_t i=0;i<w.frames;++i) {
        // A non-integral start in seconds makes double-applying the offset observable.
        double t=(double)(w.first+i)/w.rate - 576001.0/48000;
        if (t<0 || t>=40) continue;
        double phase=6.283185307179586*(200*t + .016*sin(28*t));
        double amplitude=.19+.009*sin(2.7*t);
        float x=(float)(amplitude*(sin(phase)+.49*sin(2*phase)+.32*sin(4*phase)+.11*sin(7*phase)));
        memcpy((char *)dst+4*i,&x,4);
    }
    return ct_audio_value(c,pcm,1,0);
}
