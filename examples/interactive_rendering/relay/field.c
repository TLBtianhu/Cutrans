#include "field.h"

void julia(uint8_t rgba[W*H*4], int k) {
    for (int y=0; y<H; ++y) for (int x=0; x<W; ++x) {
        double u = (2*x+1-W)/120.0, v = (2*y+1-H)/120.0;
        unsigned i=0;
        while (u*u + v*v <= 4 && i < 96) {
            double t = u*u - v*v - 0.75;
            v = 2*u*v + k/1000.0;
            u = t;
            ++i;
        }
        uint8_t *p = &rgba[4*(y*W+x)];
        if (i == 96) {
            p[0]=14; p[1]=19; p[2]=37;
        } else {
            p[0]=24+2*i; p[1]=40+2*i; p[2]=80+((i*11)%160);
        }
        p[3]=255;
    }
}
