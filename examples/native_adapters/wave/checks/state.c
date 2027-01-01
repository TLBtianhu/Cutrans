/* Exercise byte layout, restoration and rejection without a running host. */
#include "../plugin.c"
#include <assert.h>

static struct {
    size_t n, offers;
    uint64_t at;
    unsigned char bytes[1 + QS_SNAPSHOT_MAX];
} memory;

static CTV supply(CT *c, size_t size, void **out) {
    (void)c;
    assert(size <= QS_SNAPSHOT_MAX);
    memory.n = size;
    *out = memory.bytes+1; /* deliberately unaligned */
    memset(*out, 0x7f, size);
    return memory.bytes;
}

static const void *view(CTV v, size_t *n) {
    assert(v == memory.bytes);
    *n = memory.n;
    return memory.bytes+1;
}

static int submit(CT *c, const char *key, uint64_t at, CTV value) {
    (void)c;
    assert(!strcmp(key, "test") && value == memory.bytes);
    ++memory.offers;
    memory.at = at;
    return 1;
}

static CTV previous(CT *c, const char *key, uint64_t at, uint64_t *found) {
    (void)c;
    assert(!strcmp(key, "test") && memory.at <= at);
    *found = memory.at;
    return memory.bytes;
}

static void check(CT *c, unsigned rate, unsigned channels, double hold, unsigned cut) {
    QsSettings p = qs_defaults();
    p.hold_ms = hold;
    Stream s = {13, rate, qs_create(rate, channels, p)};
    Stream fresh = {13, rate, qs_create(rate, channels, p)};
    assert(s.engine && fresh.engine);
    float x[4096], y[4096], z[4096];
    uint32_t rng = 47;
    for (size_t j = 0; j < 4096; ++j) {
        rng = rng*1664525u + 1013904223u;
        x[j] = (float)((rng/2147483648.0 - 1) * (j%32 ? 0.01 : 0.35));
    }
    for (unsigned i = 0; i < cut; i += 2048)
        qs_process(s.engine, x, y, cut-i > 2048 ? 2048 : cut-i);
    size_t count = memory.offers;
    assert(save(c, "test", &s) && memory.offers == count + 1 && memory.at == cut);
    int publish = 1;
    assert(restore(c, "test", &fresh, cut, &publish) && publish);
    for (int j = 0; j < 8; ++j) {
        qs_process(s.engine, x, y, 2021);
        qs_process(fresh.engine, x, z, 2021);
        assert(!memcmp(y, z, 2021*channels*sizeof(float)));
    }
    assert(!load(c, memory.bytes, &fresh, cut+1));
    ++fresh.source;
    assert(!load(c, memory.bytes, &fresh, cut));
    --fresh.source;
    --memory.n;
    assert(!load(c, memory.bytes, &fresh, cut));
    ++memory.n;
    memory.bytes[1] ^= 1;
    assert(!load(c, memory.bytes, &fresh, cut));
    memory.bytes[1] ^= 1;
    double nan = NAN;
    memcpy(memory.bytes+1+sizeof(Saved), &nan, sizeof nan);
    assert(!load(c, memory.bytes, &fresh, cut));
    if (rate == 192000 && hold == 500) {
        s.engine->run.count = s.engine->hold + 1;
        assert(save(c, "test", &s) && memory.offers == count+1);
    }
    qs_destroy(s.engine);
    qs_destroy(fresh.engine);
}

int main(void) {
    CT c = {.abi=CT_ABI_VERSION, .buffer=supply, .data=view, .checkpoint=submit, .restore=previous};
    for (unsigned ch = 1; ch <= 2; ++ch) {
        check(&c, 8000, ch, 0, 1);
        check(&c, 44100, ch, 31.25, 66159);
        check(&c, 48000, ch, 80, 256000);
        check(&c, 192000, ch, 500, 410049);
    }
    printf("Independent state checks: %zu valid recoveries, 0 different samples.\n", memory.offers);
}
