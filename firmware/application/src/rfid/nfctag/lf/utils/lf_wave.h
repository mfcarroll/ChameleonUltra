#pragma once

#include <stdint.h>

#include "nrf_pwm.h"

// The one waveform buffer for LF types. It holds the waveform of the loaded LF slot and nothing else.
// The PWM reads the buffer while it plays, so only lf_tag_data_loadcb() may write it, and it stops the PWM first.
// The waveform must survive a switch to reader mode and back, because emulation starts again without a new load.
// Reader code must not borrow the buffer.
// The size fits 224 bits of FSK2 or FSK2a (fc/8 and fc/10) at RF/50, which need up to 1401 entries
#define LF_WAVE_MAX_ENTRIES (1408)

nrf_pwm_values_wave_form_t *lf_wave_buffer(void);

// The sequence that plays the first `entries` entries of the buffer, each one repeats + 1 times. A later call changes
// the sequence it returned before.
const nrf_pwm_sequence_t *lf_wave_sequence(uint16_t entries, uint16_t repeats);
