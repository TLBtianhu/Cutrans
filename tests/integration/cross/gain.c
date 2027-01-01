#include "bench.h"

static void (*gain[IMPLEMENTATIONS])(float *, uint64_t, float);
static double (*scale[IMPLEMENTATIONS])(int32_t, double);
static const Case cases[] = {{"gain_256", 65536}, {"gain_65536", 256}, {0}};
static float data[65538];

static float input(int i) {
    return (float)((i * 109 + 19) % 4096 - 2048) / 2048;
}

const Case *verify(void *handles[IMPLEMENTATIONS], FILE *samples) {
    int sizes[] = {0, 1, 15, 256, 257, 65536};
    for (int impl = 0; impl < IMPLEMENTATIONS; impl++) {
        gain[impl] = symbol(handles[impl], "portable_gain");
        scale[impl] = symbol(handles[impl], "portable_scale");
        for (int k = 0; k < 6; k++) {
            int size = sizes[k];
            for (int i = 0; i < size + 2; ++i) data[i] = input(i);
            gain[impl](data + 1, size, -0.375f);
            for (int i = 0; i < size + 2; ++i) {
                float expected = input(i) * ((i == 0 || i == size + 1) ? 1.0f : -0.375f);
                CHECK(data[i] == expected);
                double out = data[i];
                CHECK(fwrite(&out, sizeof out, 1, samples) == 1);
            }
            double value = scale[impl](size, 0.125);
            CHECK(value == sqrt(size * 0.125));
            CHECK(fwrite(&value, sizeof value, 1, samples) == 1);
        }
    }
    return cases;
}

void batch(const Case *test, int impl) {
    size_t size = test == cases ? 256 : 65536;
    // Exact inverse powers of two keep the working set unchanged across every pair.
    for (int i = 0; i < test->calls; i += 2) {
        gain[impl](data, size, 0.5f);
        gain[impl](data, size, 2.0f);
    }
}
