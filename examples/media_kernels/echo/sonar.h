#ifndef SONAR_H
#define SONAR_H
#include <stddef.h>
enum { RATE = 48000, PERIOD = 24000, PULSE = 96, SHOTS = 4, SAMPLES = SHOTS * PERIOD };
typedef struct { double m[SHOTS], speed, reflectivity; } Tank;
typedef struct { int offset; double metres, correlation; } Reading;
int valid(const Tank *tank);
void trace(const Tank *tank, int first, size_t length, float *out);
Reading measure(const float *samples, double speed);
#endif
