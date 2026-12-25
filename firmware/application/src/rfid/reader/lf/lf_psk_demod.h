#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "lf_frame_check.h"

#define LF_PSK_BIT_CYCLES_MIN (16)
#define LF_PSK_BIT_CYCLES_MAX (128)

// Demodulates PSK1 and PSK2 with a subcarrier of half the carrier (fc/2) from the antenna's level, one ADC sample per
// carrier cycle
typedef struct {
    lf_frame_check_t check;
    int16_t filtered[LF_PSK_BIT_CYCLES_MAX];  // the newest bit_cycles filtered samples
    uint32_t strength[LF_PSK_BIT_CYCLES_MAX];  // for each possible bit boundary: how strong the bits have been
    int32_t sum;       // of the filtered samples. Its sign is the phase of the bit that ends here
    int16_t last[2];   // the two samples before this one, the newest first
    uint32_t samples;  // samples since the start
    uint8_t at;        // samples % bit_cycles
    uint8_t block_bits;
    uint8_t boundary;  // the value of `at` where a bit ends
    bool locked;       // whether `boundary` is known
    bool has_phase;    // whether `phase` holds the bit before
    bool phase;
} lf_psk_demod_t;

// Whether this reader can read the type. PSK3 flips the phase only when a 1 follows a 0, so 0110 and 0100 look the same.
bool lf_psk_demod_supports(const protocol *p);

// Returns false if this reader can't read the type
bool lf_psk_demod_start(lf_psk_demod_t *d, const protocol *p);

// Starts over. Call it when an unknown number of samples is missing.
void lf_psk_demod_break(lf_psk_demod_t *d);

// Returns true once it has a card, and writes p->data_size bytes to data
bool lf_psk_demod_feed(lf_psk_demod_t *d, uint16_t sample, uint8_t *data);

// How strong the subcarrier is at the best bit boundary. Compare it only between equal numbers of samples of one type.
uint32_t lf_psk_demod_strength(const lf_psk_demod_t *d);
