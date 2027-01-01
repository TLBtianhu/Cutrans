// Optional public ct.mixer function. Resolve "ct_mixer_measure" with CT.symbol.
// Pass the target's normalized, read-only values and the CT* returned by that binding.
// groups is 0 for input strips, 1 for groups. peaks receives an absolute peak
// for each row in values order. Supply at least one double per row. The return
// value is the same ct.audio as ct_render, computed in that pass. On failure
// discard the peaks and immediately return NULL. No pointer is retained.
#pragma once
#include "Cutrans.h"

typedef CTV CTMixerMeasure(CT *c, CTV values, int groups, double *peaks, size_t capacity);
extern CTMixerMeasure ct_mixer_measure;

// Same pass with optional extra mutes. Resolve stable keys against this call's
// rows only. Pass one byte per track followed by one per group in values order,
// or NULL and 0 for no extra mutes. A nonzero byte silences that row. Zero
// never overrides the work's mute, solo or routing. Pass NULL and 0 for peaks
// and capacity to request only the audio. No pointers survive the call.
typedef CTV CTMixerMonitor(CT *c, CTV values, int groups, double *peaks, size_t capacity,
                           const uint8_t *muted, size_t count);
extern CTMixerMonitor ct_mixer_monitor;
