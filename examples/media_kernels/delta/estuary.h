#ifndef ESTUARY_H
#define ESTUARY_H
#include <stdint.h>

/* Estuary. Sample a stylised bathymetric chart at one instant.
 * t is tide angle in radians. Each output row is w packed RGBA8 pixels. */
void chart_row(uint8_t *out, int w, int h, int y, double t);

#endif
