#pragma once

#include <stdint.h>

#include "nrf_pwm.h"

// The one waveform buffer for LF types. It holds the waveform of the loaded LF slot and nothing else.
// The PWM reads the buffer while it plays, so write it only while the PWM is stopped. Two places do. lf_tag_data_loadcb()
// stops the PWM and masks the handlers that start it. render_trim() in lf_tag_em.c runs inside those handlers, before a
// burst starts.
// The waveform must survive a switch to reader mode and back, because emulation starts again without a new load.
// Reader code must not borrow the buffer.
// The size fits 224 bits of FSK2 or FSK2a (fc/8 and fc/10) at RF/50, which need up to 1401 entries
#define LF_WAVE_MAX_ENTRIES (1408)

nrf_pwm_values_wave_form_t *lf_wave_buffer(void);

// The sequence that plays the first `entries` entries of the buffer, each one repeats + 1 times. A later call changes
// the sequence it returned before. With repeats, it writes repeats + 1 copies of the last entry behind the waveform, so
// the buffer needs room for them.
const nrf_pwm_sequence_t *lf_wave_sequence(uint16_t entries, uint16_t repeats);

// The PWM ignores a sequence's repeats for the last entry before LOOPSDONE. A burst of lf_wave_sequence() would then cut
// its last bit short. If that sequence has repeats, play these two in turn instead: every entry but the last, and the
// last one written out without repeats. Call these two functions only after lf_wave_sequence() has returned a sequence
// with repeats.
const nrf_pwm_sequence_t *lf_wave_body(void);
const nrf_pwm_sequence_t *lf_wave_last_entry(void);
