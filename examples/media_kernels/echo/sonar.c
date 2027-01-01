#include "sonar.h"
#include <math.h>

int valid(const Tank *t) {
    for (int i=0; i<SHOTS; ++i)
        if (!(t->m[i]>=2 && t->m[i]<=55)) return 0;
    return t->speed>=300 && t->speed<=380 &&
           t->reflectivity>=0.05 && t->reflectivity<=0.85;
}

// 2 ms, 4–9 kHz linear sweep, tapered endpoints. The return is inverted.
static double ping(int k) {
    if (k<0 || k>=PULSE) return 0;
    double u=(double)k/(PULSE-1);
    return 0.38*(1-cos(2*M_PI*u))*sin(2*M_PI*(4000+2500*u)*k/RATE);
}

void trace(const Tank *tank, int first, size_t length, float *out) {
    for (size_t i=0; i<length; ++i) {
        int p=first+(int)i;
        if (p<0 || p>=SAMPLES) { out[i]=0; continue; }
        int delay=(int)lround(2*tank->m[p/PERIOD]*RATE/tank->speed);
        int k=p%PERIOD;
        out[i]=(float)(ping(k)-tank->reflectivity*ping(k-delay));
    }
}

Reading measure(const float *samples, double speed) {
    double energy=0;
    for (int k=0; k<PULSE; ++k) energy+=samples[k]*samples[k];
    Reading best={0};
    if (energy<1e-9) return best;
    for (int i=PULSE; i<=PERIOD-PULSE; ++i) {
        // Skip silent windows before correlating with the outgoing pulse.
        if (!samples[i+PULSE/2]) continue;
        double dot=0;
        for (int k=0; k<PULSE; ++k) dot-=samples[i+k]*samples[k];
        if (dot>best.correlation*energy)
            best=(Reading){i, i*speed/(2*RATE), dot/energy};
    }
    return best;
}
