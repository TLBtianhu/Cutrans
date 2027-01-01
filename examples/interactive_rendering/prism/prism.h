#ifndef PRISM_H
#define PRISM_H
#include <stdint.h>

enum { PW = 480, PH = 300 };
typedef struct { double x, y; } Point;
typedef uint8_t Plate[PH][PW][4];

// Slide the top vertex between the two feet of the glass triangle.
void exposure(Plate photo, Point top);
#endif
