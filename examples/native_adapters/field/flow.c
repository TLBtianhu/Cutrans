#include "flow.h"
#include <math.h>

typedef struct { float x, y; } Point;
typedef struct { Point core[3]; float strength[3]; float drift; } Stream;

bool flow_valid(Flow p) {
    return p.width && p.width <= 8192 && p.height && p.height <= 8192 &&
        p.length >= 1 && p.length <= 96 && fabsf(p.twist) <= 4.0f &&
        fabsf(p.phase) <= 1e6f;
}

static Stream currents(Flow p) {
    float a = (p.phase - floorf(p.phase)) * 6.283185307f;
    return (Stream){
        .core = {{-.31f + .073f*cosf(a), -.077f + .084f*sinf(a)},
                 {.23f + .081f*sinf(a), .108f - .074f*cosf(a)},
                 {.12f + .2f*cosf(a), -.34f + .035f*sinf(a)}},
        .strength = {.157f*p.twist, -.127f*p.twist, -.044f*p.twist},
        .drift = .26f + .047f*sinf(a),
    };
}

/* A uniform current superimposed on three smooth vortices. */
static Point velocity(const Stream *s, Point pt) {
    Point v = {s->drift, -.034f};
    for (int i = 0; i < 3; ++i) {
        float x = pt.x - s->core[i].x, y = pt.y - s->core[i].y;
        float w = s->strength[i] / (.003f + x*x + y*y);
        v.x -= y*w;
        v.y += x*w;
    }
    return v;
}

static float grain(uint32_t x, uint32_t y, uint32_t seed) {
    uint32_t n = x*0x9e3779b1u + y*0x85ebca77u + seed;
    n = (n ^ (n >> 16)) * 0x7feb352du;
    n = (n ^ (n >> 15)) * 0x846ca68bu;
    return (float)((n ^ (n >> 16)) & 65535u) / 65535.f;
}

static float blend(float a, float b, float t) { return a + t*(b-a); }

/* Sample the infinite noise plane. Negative integer coordinates wrap as unsigned. */
static float texture(Point q, float scale, uint32_t seed) {
    float x = q.x*scale, y = q.y*scale;
    int ix = (int)floorf(x), iy = (int)floorf(y);
    float fx = x - (float)ix, fy = y - (float)iy;
    uint32_t i = (uint32_t)ix, j = (uint32_t)iy;
    float top = blend(grain(i,j,seed), grain(i+1,j,seed), fx);
    float bottom = blend(grain(i,j+1,seed), grain(i+1,j+1,seed), fx);
    return blend(top, bottom, fy);
}

static float unit(float f) { return f < 0 ? 0 : f > 1 ? 1 : f; }

static void shade(uint8_t *dst, float t) {
    const float ramp[][3] = {{3,9,32},{13,39,85},{13,130,145},
                             {126,215,188},{253,201,102},{255,252,230}};
    float u = unit(t)*5.f;
    unsigned i = u >= 5 ? 4 : (unsigned)u;
    for (unsigned k=0; k<3; ++k)
        dst[k] = (uint8_t)(.5f + blend(ramp[i][k],ramp[i+1][k],u-i));
    dst[3] = 255;
}

bool flow_paint(Flow p, uint8_t *rgba, size_t stride, FlowStop stop, void *context) {
    if (!flow_valid(p) || !rgba || stride < p.width*4u) return false;
    Stream stream = currents(p);
    float step = 1.21f / p.height, scale = p.height / 1.37f;
    float gain = .51f * sqrtf(2.f*p.length + 1.f);
    for (unsigned y=0; y<p.height; ++y) {
        if (stop && stop(context,y)) return false;
        uint8_t *dst = rgba + y*stride;
        for (unsigned x=0; x<p.width; ++x, dst+=4) {
            Point pt = {(x+.5f-p.width*.5f)/p.height, (y+.5f)/p.height-.5f};
            Point initial = velocity(&stream, pt);
            float total = texture(pt,scale,p.seed);
            /* Trace both directions, using a triangular smoothing window. */
            for (int direction=-1; direction<=1; direction+=2) {
                Point q = pt, v = initial;
                for (unsigned k=0; k<p.length; ++k) {
                    float dt = direction*step / sqrtf(v.x*v.x+v.y*v.y+1e-8f);
                    q.x += v.x*dt;
                    q.y += v.y*dt;
                    float weight = (float)(p.length-k)/(p.length+1u);
                    total += weight*texture(q,scale,p.seed);
                    v = velocity(&stream,q);
                }
            }
            float detail = (total/(p.length+1u)-.5f)*gain;
            float speed = sqrtf(initial.x*initial.x+initial.y*initial.y);
            shade(dst,.17f + .45f*unit(speed) + detail);
        }
    }
    return true;
}
