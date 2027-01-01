// Reference uses an explicit speaker table, not the module's own speaker
// routine. This makes a layout error distinguishable from a weights error.
#include "bench.h"

typedef int (*Speaker)(int, int, double *);
typedef int (*Weights)(double *, const double *, const double *, int, int);
static Weights weights[IMPLEMENTATIONS];
static const Case cases[] = {
    {"stereo", 262144}, {"spatial_8", 65536}, {"spatial_128", 4096}, {0}
};
static double positions[256][3], speakers[3 * 1024], out[1024];

static void compare(FILE *samples, double value, double expected) {
    CHECK(isfinite(value) && fabs(value - expected) < 2e-12);
    CHECK(fwrite(&value, sizeof value, 1, samples) == 1);
}

const Case *verify(void *handles[IMPLEMENTATIONS], FILE *samples) {
    for (int j = 0; j < 256; ++j) {
        for (int c = 0; c < 3; ++c) {
            positions[j][c] = ((j * (c * 16 + 3) + c * 9) % 257 - 128) / 128.0;
        }
    }
    positions[255][0] = 1;
    for (int j = 0; j < 3072; ++j) speakers[j] = (j * 73 % 509 - 254) / 256.0;
    for (int impl = 0; impl < IMPLEMENTATIONS; ++impl) {
        Speaker speaker = symbol(handles[impl], "ct_pan_speaker");
        weights[impl] = symbol(handles[impl], "ct_pan_weights");
        CHECK(!speaker(-1, 2, out) && !speaker(2, 2, out));
        CHECK(!weights[impl](out, NULL, speakers, 8, 0));
        CHECK(!weights[impl](out, positions[0], speakers, 8, 1));
        int sizes[] = {1, 2, 8, 128, 1024};
        for (int c = 0; c < 5; ++c) {
            int n = sizes[c];
            for (int j = 0; j < n; ++j) {
                double angle = j * (2 * acos(-1)) / n;
                CHECK(speaker(j, n, out) == 1);
                compare(samples, out[0], n == 1 ? 0 : n == 2 ? 2 * j - 1 : sin(angle));
                compare(samples, out[1], n < 3 ? 0 : cos(angle));
                compare(samples, out[2], 0);
            }
            for (int step = 0; step < 17; ++step) {
                const double *p = positions[step == 16 ? 255 : step * 16];
                CHECK(weights[impl](out, p, speakers, n, n == 2));
                double energy = 0;
                long double expected[1024], norm = 0;
                for (int j = 0; j < n; ++j) {
                    long double distance2 = 0;
                    for (int k = 0; k < 3; ++k) {
                        long double delta = p[k] - speakers[3 * j + k];
                        distance2 += delta * delta;
                    }
                    expected[j] = 1 / (distance2 > 1e-12L ? distance2 : 1e-12L);
                    norm += expected[j] * expected[j];
                    energy += out[j] * out[j];
                }
                CHECK(fabs(energy - 1) < 2e-12);
                for (int j = 0; j < n; ++j) {
                    double amp = n == 2 ? sqrt((1 + (2 * j - 1) * p[0]) / 2)
                                        : (double)(expected[j] / sqrtl(norm));
                    compare(samples, out[j], amp);
                }
            }
        }
    }
    return cases;
}

void batch(const Case *test, int impl) {
    int n = test == cases ? 2 : test == cases + 1 ? 8 : 128;
    int count = 0;
    for (int j = 0; j < test->calls; ++j)
        count += weights[impl](out, positions[j & 255], speakers, n, n == 2);
    CHECK(count == test->calls);
}
