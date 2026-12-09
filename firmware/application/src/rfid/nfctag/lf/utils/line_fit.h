#pragma once

// The strongest line in a capture's spectrum. Plain C with no SDK calls, so a host build can test it.

#include <stdint.h>

#define LINE_FIT_FFT_MAX (4096)  // the largest FFT; the work buffer holds this many floats

// The strongest line in the spectrum of x[0..n): an FFT of nfft points (a power of two, at most LINE_FIT_FFT_MAX; n is
// cut or zero-padded to it), then a Goertzel search around the best bin. Lines below min_hz are skipped. work holds
// nfft floats. Returns the line's frequency in Hz (0 if none) and sets *snr_db against the median bin.
float line_fit(const int16_t *x, uint32_t n, uint32_t nfft, float fs, float min_hz, float *work, float *snr_db);

// The phase of x's line at f Hz, in radians, at sample (n - 1) / 2 (rounded down): there the line is cos(phase). A
// whole sample, because a carrier's alias has the carrier's phase only at the sample times. A Hann window, as
// line_fit(). x's mean is removed.
float line_phase(const int16_t *x, uint32_t n, float f, float fs);
