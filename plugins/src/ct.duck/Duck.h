#pragma once
#include "audio/PCM.h"

#ifdef __cplusplus
extern "C" {
#endif

// Instant compressor gain from a nonnegative peak and positive linear threshold.
// ratio >= 1. Invalid input returns NaN.
double ct_duck_gain(double peak, double threshold, double ratio);

// External sidechain. Linear depth and threshold, attack and release in ms.
typedef struct { double depth, threshold, attack, release; } CTDuck;

int ct_duck_history(CTDuck settings, uint32_t rate, uint32_t *history);

// side must cover target and the required history. Writes target.frames gains
// to a separate buffer. The caller keeps all input and output storage.
int ct_duck_envelope(CTDuck settings, CTPCM side, CTAudioWindow target, float *gain);

#ifdef __cplusplus
}
#endif
