#ifndef ORBIT_H
#define ORBIT_H

#include <stddef.h>
#include <stdint.h>

// One straight-alpha sRGB image, top to bottom. No ownership transfer.
void orbit_draw(uint8_t *rgba, size_t pitch, int width, int height,
                double seconds, double tilt_degrees);

#endif
