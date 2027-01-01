#include "quietspan.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    double power;
    uint64_t frame;
} Peak;

struct QuietSpan {
    QsSettings settings;
    unsigned channels, window, hold;
    double b0, a1, a2, attack, release;
    double (*history)[2];
    Peak *queue;
    struct {
        double z1[2], z2[2], sum[2], fresh[2];
        unsigned pos, head, count;
        QsMeter meter;
    } run;
};

QsSettings qs_defaults(void) {
    return (QsSettings){-34.0, 3.0, 24.0, 80.0, 3.0, 125.0, 85.0};
}

static int between(double x, double lo, double hi) {
    return x >= lo && x <= hi;
}

QuietSpan *qs_create(unsigned rate, unsigned channels, QsSettings p) {
    if (rate < 8000 || rate > 192000 || (channels != 1 && channels != 2) ||
        !between(p.threshold_db, -96, 0) || !between(p.ratio, 1, 20) ||
        !between(p.range_db, 0, 96) || !between(p.hold_ms, 0, 500) ||
        !between(p.attack_ms, 0.1, 500) || !between(p.release_ms, 1, 3000) ||
        !between(p.highpass_hz, 0, 1000)) return NULL;

    QuietSpan *s = calloc(1, sizeof *s);
    if (!s) return NULL;
    s->settings = p;
    s->channels = channels;
    s->window = (rate + 50) / 100; /* 10 ms RMS */
    s->hold = (unsigned)lround(rate * p.hold_ms / 1000.0);
    s->history = calloc(s->window, sizeof *s->history);
    s->queue = calloc(s->hold + 1, sizeof *s->queue);
    if (!s->history || !s->queue) {
        qs_destroy(s);
        return NULL;
    }
    /* Second-order Butterworth high-pass on the detector only. */
    double k = tan(3.141592653589793 * p.highpass_hz / rate);
    double d = 1.4142135623730951 * k;
    s->b0 = 1.0 / (1.0 + d + k*k);
    s->a1 = 2.0 * (k*k - 1.0) * s->b0;
    s->a2 = (1.0 - d + k*k) * s->b0;
    s->attack = -expm1(-1000.0 / (rate * p.attack_ms));
    s->release = -expm1(-1000.0 / (rate * p.release_ms));
    qs_reset(s);
    return s;
}

void qs_destroy(QuietSpan *s) {
    if (!s) return;
    free(s->history);
    free(s->queue);
    free(s);
}

void qs_reset(QuietSpan *s) {
    memset(&s->run, 0, sizeof s->run);
    memset(s->history, 0, s->window * sizeof *s->history);
    s->run.meter.reduction_db = s->settings.ratio == 1 ? 0 : s->settings.range_db;
}

QsMeter qs_meter(const QuietSpan *s) {
    return s->run.meter;
}

/* Monotone deque. Each level is inserted once and removed at most once.
   Include both the current frame and its preceding hold interval. */
static double held_power(QuietSpan *s, double power, uint64_t now) {
    const unsigned cap = s->hold + 1;
    unsigned head = s->run.head, n = s->run.count;
    if (n && now - s->queue[head].frame > s->hold) {
        if (++head == cap) head = 0;
        --n;
    }
    while (n) {
        unsigned back = head + n - 1;
        if (back >= cap) back -= cap;
        if (s->queue[back].power > power) break;
        --n;
    }
    unsigned pos = head + n;
    if (pos >= cap) pos -= cap;
    s->queue[pos] = (Peak){power, now};
    s->run.head = head;
    s->run.count = n + 1;
    return s->queue[head].power;
}

static double reduction(const QsSettings *p, double power) {
    if (p->ratio == 1 || p->range_db == 0) return 0;
    if (power <= 0) return p->range_db;
    const double below = p->threshold_db - 10 * log10(power);
    /* Quadratic 6 dB soft knee joins the two slopes continuously. */
    if (below <= -3) return 0;
    double x = below < 3 ? (below + 3) * (below + 3) / 12 : below;
    return fmin(p->range_db, (p->ratio - 1) * x);
}

void qs_process(QuietSpan *s, const float *input, float *output, size_t frames) {
    QsMeter *m = &s->run.meter;
    for (size_t i = 0; i < frames; ++i) {
        double samples[2];
        for (unsigned c = 0; c < s->channels; ++c) {
            double x = *input++;
            if (!isfinite(x)) x = 0;
            samples[c] = x;
            m->input_peak = fmax(m->input_peak, fabs(x));
            double y = x;
            if (s->settings.highpass_hz > 0) {
                double b = s->b0 * x;
                y = b + s->run.z1[c];
                s->run.z1[c] = s->run.z2[c] - 2*b - s->a1*y;
                s->run.z2[c] = b - s->a2*y;
                if (fabs(s->run.z1[c]) + fabs(s->run.z2[c]) < 1e-30)
                    s->run.z1[c] = s->run.z2[c] = 0;
            }
            double *old = &s->history[s->run.pos][c];
            s->run.sum[c] -= *old;
            *old = y*y;
            s->run.sum[c] += *old;
            s->run.fresh[c] += *old;
        }
        /* Restart the sliding sum from the last full window without
           rescanning its samples or accumulating drift across windows. */
        if (++s->run.pos == s->window) {
            s->run.pos = 0;
            for (unsigned c = 0; c < s->channels; ++c) {
                s->run.sum[c] = s->run.fresh[c];
                s->run.fresh[c] = 0;
            }
        }
        double link = fmax(s->run.sum[0], s->run.sum[1]) / s->window;
        double target = reduction(&s->settings, held_power(s, link, m->frames));
        double speed = target < m->reduction_db ? s->attack : s->release;
        m->reduction_db += (target - m->reduction_db) * speed;
        if (m->reduction_db < 1e-12) m->reduction_db = 0;
        double gain = exp(-0.11512925464970229 * m->reduction_db); /* 10^(-dB/20) */
        for (unsigned c = 0; c < s->channels; ++c) {
            float y = (float)(samples[c] * gain);
            *output++ = y;
            m->output_peak = fmax(m->output_peak, fabs(y));
        }
        ++m->frames;
    }
}
