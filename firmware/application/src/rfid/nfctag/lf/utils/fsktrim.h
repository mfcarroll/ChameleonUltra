#pragma once

// FSK emulation (HID Prox, ioProx, Paradox) at a 16 MHz PWM base, with a subcarrier trim.
//
// The protocol modulators write each subcarrier period as counter_top = carrier cycles x LF_FSK_TICKS_PER_CYCLE
// (fc/8 = 1024, fc/10 = 1280) and channel_0 = counter_top / 2, so with no trim the timing is the 125 kHz base's.
// lf_fsk_prepare() then spreads the trim over the frame. It recovers each period's nominal length by rounding to a whole
// carrier cycle, so it can run again on a trimmed sequence with a new trim. Only while the PWM is not playing it.

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "nrf_pwm.h"

#define LF_FSK_TICKS_PER_CYCLE (128u)  // 16 MHz / 125 kHz
#define LF_FSK_TRIM_MAX_PPM (36000u)   // |trim| is clamped to this fraction of the frame's ticks

// Rewrites k periods in place: the nominal lengths, channel_0 = nominal / 2, then the frame |trim| ticks shorter
// (trim > 0, a faster subcarrier) or longer (trim < 0), spread over the periods in proportion to their lengths.
// Returns the trim applied, after the clamp. *frame_ticks (optional) gets the frame's ticks after the trim.
int32_t lf_fsk_prepare(nrf_pwm_values_wave_form_t *v, size_t k, int32_t trim, uint32_t *frame_ticks);

// FSK2a bits of whole subcarrier periods. With g_lf_fsk_exact_bits set, each bit ends at the period edge nearest its
// nominal boundary (bit_cycles carrier cycles per bit, from the frame's start), so the frame keeps the nominal bit
// rate: fc/8 at RF/50 then takes 6 or 7 periods, 50 cycles on average. Without it, a bit is loops periods (fc/8: 6 x 8
// = 48 cycles, 4 % short of RF/50). The loader sets g_lf_fsk_exact_bits before it calls a modulator.
extern bool g_lf_fsk_exact_bits;
typedef struct {
    uint32_t cycles;  // carrier cycles emitted in this frame
    uint32_t bits;    // bits emitted in this frame
} lf_fsk_bitclock_t;
// top: the period in carrier cycles. Writes 16 MHz tops at v[*k...].
void lf_fsk_emit_bit(nrf_pwm_values_wave_form_t *v, uint16_t *k, lf_fsk_bitclock_t *c, uint16_t top, uint16_t loops,
                     uint16_t bit_cycles);
