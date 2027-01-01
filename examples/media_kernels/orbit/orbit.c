#include "orbit.h"

#include <math.h>

typedef struct { float r, g, b, a; } Color;
static float unit(float x) { return fminf(1.0f, fmaxf(x, 0.0f)); }
static float sq(float x) { return x * x; }
static uint8_t byte(float x) { return (uint8_t)(255 * unit(x) + 0.5f); }
static unsigned scramble(unsigned x) {
    x ^= x >> 16; x *= 0x7feb352du;
    x ^= x >> 15; x *= 0x846ca68bu;
    return x ^ (x >> 16);
}
static Color mix(Color a, Color b, float f) {
    return (Color){ a.r + (b.r-a.r)*f, a.g + (b.g-a.g)*f,
                    a.b + (b.b-a.b)*f, a.a + (b.a-a.a)*f };
}

void orbit_draw(uint8_t *rgba, size_t pitch, int width, int height,
                double seconds, double tilt_degrees) {
    const float angle = (float)(tilt_degrees * 0.017453292519943295);
    const float cs = cosf(angle), sn = sinf(angle);
    const float phase = (float)(fmod(seconds, 8.0) * 0.7853981633974483);
    const float mx = 2.12f*cosf(phase + 0.3f), my = 0.64f*sinf(phase + 0.3f);
    const float radius = fminf(width * 0.192f, height * 0.273f);
    const float px = 1.0f / radius;
    const Color ink = {0.032f, 0.034f, 0.116f, 1};
    const Color apricot = {1.0f, 0.69f, 0.43f, 1};
    const Color sun = {1.0f, 0.957f, 0.76f, 1};
    const Color frost = {0.31f, 0.85f, 0.91f, 1};
    for (int j = 0; j < height; ++j) {
        uint8_t *dst = rgba + pitch * j;
        const float y = (j + 0.5f - 0.5f * height) * px;
        for (int i = 0; i < width; ++i) {
            const float x = (i + 0.5f - 0.5f * width) * px;
            const float u = x*cs - y*sn, v = y*cs + x*sn;
            const float rr = x*x + y*y, r = sqrtf(rr);
            const unsigned seed = scramble((unsigned)j * 65537u + i);
            const float dust = (seed & 255) * (0.018f/255) - 0.009f;
            float glow = 1.0f / (1 + 9*sq(r-0.92f));
            Color c = mix((Color){0.015f, 0.042f, 0.121f, 0.26f},
                          (Color){0.17f, 0.35f, 0.49f, 0.93f}, glow);
            c = mix(c, apricot, glow*unit(0.35f-0.7f*x-0.4f*y));
            if ((seed >> 20) < 9) c = mix(c, sun, 0.3f+(seed & 127)*0.004f);

            if (r < 1+px) {
                float z = sqrtf(unit(1-rr));
                float light = unit(-0.84f*x-0.5f*y-0.38f*z);
                float cloud = 0.93f + 0.07f*sinf(43*v + 2.1f*z + 0.5f*sinf(7*u+phase));
                Color planet = mix(ink, (Color){0.96f,0.27f,0.13f,1}, cloud*light);
                planet = mix(planet, apricot, sq(light)*cloud);
                planet = mix(planet, mix(frost, sun, unit(0.38f-x-y)), unit(1-2.9f*z));
                c = mix(c, planet, unit((1-r)/px+0.5f));
            }
            // Far half of the annulus disappears behind the planet.
            if (r >= 1 || v > 0) {
                float d = sqrtf(u*u + sq(v/0.302f));
                if (d < 2.34f) {
                    float band = unit((d-1.29f)/px)*unit((1.90f-d)/px);
                    float line = unit(0.5f+(0.008f-fabsf(d-2.12f))/px);
                    float gap = unit(0.5f+(fabsf(d-1.73f)-0.037f)/px);
                    float ripple = 0.67f + 0.17f*sinf(d*87) + 0.08f*sinf(d*141);
                    Color rings = mix(frost, apricot, unit(0.5f-0.64f*u));
                    c = mix(c, rings, band * gap * ripple + line*0.76f);
                }
            }
            if (my > 0 || r > 1) {
                float moon = sqrtf(sq(u-mx)+sq(v-my));
                if (moon < 0.117f+px) {
                    Color m = mix(sun, ink, unit(0.35f+7*(u-mx)+3*(v-my)));
                    c = mix(c, m, unit((0.117f-moon)/px+0.5f));
                }
            }
            *dst++ = byte(c.r+dust); *dst++ = byte(c.g+dust);
            *dst++ = byte(c.b+dust); *dst++ = byte(c.a);
        }
    }
}
