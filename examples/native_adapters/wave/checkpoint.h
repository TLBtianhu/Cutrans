/* QuietSpan v1 snapshots, LP64 little endian. No pointers or inactive queue slots.
   The position is the number of completed frames, not a byte offset. */
#pragma once

#define QS_MAGIC UINT64_C(0x515350414E000001)
#define QS_SNAPSHOT_MAX (1024u * 1024u)

typedef struct {
    uint64_t magic, source, rate, channels, count;
    QsSettings settings;
    QsMeter meter;
    double z1[2], z2[2], sum[2], fresh[2];
} Saved;
_Static_assert(sizeof(Saved) == 192 && sizeof(Peak) == 16, "unexpected snapshot padding");

static size_t saved_size(const QuietSpan *q, unsigned n) {
    return sizeof(Saved) + sizeof *q->history * q->window + sizeof(Peak) * n;
}

static int save(CT *c, const char *key, const Stream *s) {
    const QuietSpan *q = s->engine;
    size_t size = saved_size(q, q->run.count);
    if (!q->run.count || size > QS_SNAPSHOT_MAX) return 1;
    void *out = NULL;
    CTV bytes = c->buffer(c, size, &out);
    if (!bytes || !out) return 0;
    Saved a = {.magic=QS_MAGIC, .source=s->source, .rate=s->rate, .channels=q->channels,
               .count=q->run.count, .settings=q->settings, .meter=qs_meter(q)};
    memcpy(a.z1, q->run.z1, sizeof a.z1);
    memcpy(a.z2, q->run.z2, sizeof a.z2);
    memcpy(a.sum, q->run.sum, sizeof a.sum);
    memcpy(a.fresh, q->run.fresh, sizeof a.fresh);
    unsigned char *p = out;
    memcpy(p, &a, sizeof a);
    p += sizeof a;
    memcpy(p, q->history, q->window * sizeof *q->history);
    p += q->window * sizeof *q->history;
    unsigned tail = q->hold + 1 - q->run.head;
    if (tail > a.count) tail = (unsigned)a.count;
    memcpy(p, q->queue + q->run.head, tail * sizeof(Peak));
    memcpy(p + tail * sizeof(Peak), q->queue, (a.count - tail) * sizeof(Peak));
    (void)c->checkpoint(c, key, a.meter.frames, bytes);
    return 1;
}

/* On failure the caller resets before using the engine. */
static int load(CT *c, CTV bytes, Stream *s, uint64_t at) {
    QuietSpan *q = s->engine;
    size_t size = 0;
    const unsigned char *p = c->data(bytes, &size);
    Saved a;
    if (!p || size < sizeof a || size > QS_SNAPSHOT_MAX) return 0;
    memcpy(&a, p, sizeof a);
    if (a.magic != QS_MAGIC || a.source != s->source || a.rate != s->rate ||
        a.channels != q->channels || memcmp(&a.settings, &q->settings, sizeof a.settings) ||
        !at || a.meter.frames != at || !a.count || a.count > q->hold + 1 || a.count > at ||
        size != saved_size(q, (unsigned)a.count) ||
        !between(a.meter.reduction_db, 0, q->settings.range_db) ||
        !isfinite(a.meter.input_peak) || !isfinite(a.meter.output_peak)) return 0;
    for (int i = 0; i < 2; ++i)
        if (!isfinite(a.z1[i]) || !isfinite(a.z2[i]) || !isfinite(a.sum[i]) ||
            !isfinite(a.fresh[i])) return 0;
    p += sizeof a;
    memcpy(q->history, p, q->window * sizeof *q->history);
    for (unsigned j = 0; j < q->window; ++j)
        for (int i = 0; i < 2; ++i)
            if (!(q->history[j][i] >= 0) || !isfinite(q->history[j][i])) return 0;
    p += q->window * sizeof *q->history;
    memcpy(q->queue, p, a.count * sizeof(Peak));
    for (unsigned i = 0; i < a.count; ++i) {
        const Peak *b = &q->queue[i];
        if (!isfinite(b->power) || b->frame >= at || at-1-b->frame > q->hold ||
            (i && (q->queue[i-1].frame >= b->frame || q->queue[i-1].power <= b->power))) return 0;
    }
    if (q->queue[a.count-1].frame != at-1) return 0;
    q->run.pos = (unsigned)(at % q->window);
    q->run.head = 0;
    q->run.count = (unsigned)a.count;
    q->run.meter = a.meter;
    memcpy(q->run.z1, a.z1, sizeof a.z1);
    memcpy(q->run.z2, a.z2, sizeof a.z2);
    memcpy(q->run.sum, a.sum, sizeof a.sum);
    memcpy(q->run.fresh, a.fresh, sizeof a.fresh);
    return 1;
}
