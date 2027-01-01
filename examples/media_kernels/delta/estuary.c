#include "estuary.h"
#include <math.h>

/* The two tidal channels meander at different rates. A dark contour separates
 * each pair of shallow-water bands, with an ochre fringe on exposed mud. */
void chart_row(uint8_t *out, int w, int h, int y, double t) {
    const double v = (2.*y + 1 - h) / h;
    const double bend = .29*sin(4*v + .7*t) + .11*sin(8*v - t);
    const double fork = .64*cos(2*v - .5*t);
    const double islet = .086*cos(13*v + .31*t);
    const uint8_t palette[][3] = {
        {8,30,52}, {9,53,77}, {11,80,99}, {16,110,127}, {30,145,148},
        {82,180,166}, {152,206,179}, {242,213,150}, {227,154,92}, {200,95,68}
    };
    for(int x=0; x<w; ++x){
        double u = (2.*x + 1 - w) / h + .06*sin(16*v + 3.*x/w);
        double distance = fmin(fabs(u - bend + .29), fabs(u - fork - .15)*1.8);
        double d = 10 - 8.7*distance + .71*sin(9*u-5*v+t)
                   + 6*islet*cos(14*u-2*v) - 1.1*cos(t);
        d = fmax(0., fmin(9.9, d));
        int band = (int)d;
        double shade = band && d-band < .085 ? .52 : 1.;
        for (int k=0; k<3; ++k) out[4*x+k]=(uint8_t)(shade*palette[band][k]);
        out[4*x+3] = 255;
    }
}
