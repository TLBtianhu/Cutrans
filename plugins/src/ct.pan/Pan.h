#pragma once
#ifdef __cplusplus
extern "C" {
#endif

// 0-based channel, 1..1024 channels. Write one consecutive x,y,z triple.
// Return 1 on success or 0 on failure. Discard output on failure.
int ct_pan_speaker(int channel, int channels, double *out);

// point contains x,y,z, each in [-1,1]. Stereo uses only x and requires
// channels == 2. Otherwise speakers has channels consecutive x,y,z triples.
// Write channels normalized amplitudes to a separate output array.
// Return 1 on success or 0 on failure. No pointer is retained.
int ct_pan_weights(double *weights, const double *point, const double *speakers,
                   int channels, int stereo);

#ifdef __cplusplus
}
#endif
