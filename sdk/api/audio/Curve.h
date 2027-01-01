// Link ct.curve. Interpolation mode belongs to the left endpoint.
#pragma once
#include "Cutrans.h"
#ifdef __cplusplus
extern "C" {
#endif

// Rows use t (seconds), the selected number field and optional ease.
// Skips incomplete points, clamps outside the range, uses fallback for no points.
double ct_curve_value(CT *c, CTV points, const char *field, double seconds, double fallback);

typedef enum {
    CT_CURVE_LINEAR, CT_CURVE_HOLD, CT_CURVE_IN, CT_CURVE_OUT, CT_CURVE_SMOOTH, CT_CURVE_SMOOTHER
} CTCurveEase;
typedef struct {
    double t, value;
    CTCurveEase ease;
} CTCurveKey;

// Fast path for prevalidated, strictly time-ordered, finite points.
double ct_curve_sample(const CTCurveKey *points, size_t count, double seconds, double fallback);

#ifdef __cplusplus
}
#endif
