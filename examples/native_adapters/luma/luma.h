#ifndef LUMA_H
#define LUMA_H
#include <stddef.h>
#include <stdint.h>

/* Display-referred, straight-alpha RGBA8. Strides are positive, in bytes.
   Input, output and scratch must be disjoint. No global state or allocation.
   One column per image pixel in a row. The three fields store sums of
   alpha, alpha times luma and alpha times squared luma, respectively. */
typedef struct { uint32_t a, y, yy; } LumaColumn;
typedef struct {
    int radius;         /* 1..127 pixels, clipped at boundaries */
    int strength;       /* -100..300 percent, negative to suppress noise */
    int noise;          /* 0..64 luma codes, estimated noise RMS */
    int edge;           /* 1..255 luma codes, edge protection threshold */
} LumaSettings;
#define LUMA_DEFAULTS { 9, 120, 4, 32 }

int luma_valid(LumaSettings settings);
/* Return 0 for success, -1 for invalid input or insufficient scratch.
   For strength 0 no scratch is needed. */
int luma_apply(const uint8_t *src, size_t src_stride, uint8_t *dst, size_t dst_stride,
               int width, int height, LumaSettings settings,
               LumaColumn *scratch, size_t column_count);
#endif
