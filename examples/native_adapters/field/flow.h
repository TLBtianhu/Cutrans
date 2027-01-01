#ifndef FIELD_FLOW_H
#define FIELD_FLOW_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct {
    unsigned width, height, length;
    uint32_t seed;
    float phase, twist;
} Flow;

/* phase is in turns. Length counts samples on each side of each streamline. */
bool flow_valid(Flow p);
/* Caller owns RGBA8 storage. Callback returns true to abort at a row boundary. */
typedef bool (*FlowStop)(void *context, unsigned rows);
bool flow_paint(Flow p, uint8_t *rgba, size_t stride, FlowStop stop, void *context);
#endif
