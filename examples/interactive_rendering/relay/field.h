#ifndef FIELD_H
#define FIELD_H
#include <stdint.h>
enum { W = 192, H = 108 };
/* Sample the escape time of z^2 + (-0.75 + i*k/1000) in a fixed complex plane. */
void julia(uint8_t rgba[W*H*4], int k);
#endif
