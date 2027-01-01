#ifndef QUIETSPAN_H
#define QUIETSPAN_H

#include <stddef.h>
#include <stdint.h>

/* Causal, linked downward expander. One stream per instance. */
typedef struct {
    double threshold_db, ratio, range_db, hold_ms, attack_ms, release_ms, highpass_hz;
} QsSettings;

typedef struct {
    uint64_t frames;
    double input_peak, output_peak, reduction_db;
} QsMeter;

typedef struct QuietSpan QuietSpan;

QsSettings qs_defaults(void);
/* NULL means invalid parameters or allocation failure. */
QuietSpan *qs_create(unsigned rate, unsigned channels, QsSettings settings);
void qs_destroy(QuietSpan *stream);
void qs_reset(QuietSpan *stream);
/* Interleaved samples, mono or stereo. Identical input and output pointers are OK.
   Nonfinite samples are treated as silence. No allocations during processing. */
void qs_process(QuietSpan *stream, const float *input, float *output, size_t frames);
QsMeter qs_meter(const QuietSpan *stream);

#endif
