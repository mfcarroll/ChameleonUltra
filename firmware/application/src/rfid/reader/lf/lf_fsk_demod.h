#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "fskdemod.h"
#include "lf_frame_check.h"

// Demodulates FSK from the antenna's level, one ADC sample per carrier cycle
typedef struct {
    lf_frame_check_t check;
    // One decoder per stream. fsk_feed() never moves its bit boundaries, and the second decoder starts half a bit later.
    // One of the two is then within a quarter of a bit of the card's boundaries.
    fsk_t *fsk[LF_FRAME_STREAMS];
    uint8_t skip;  // samples that the second decoder still leaves out
    float contrast[LF_FRAME_STREAMS];  // running mean of fsk_t.contrast
} lf_fsk_demod_t;

// Returns false if this reader can't read the type, or if there isn't enough memory. Call lf_fsk_demod_stop() either way.
bool lf_fsk_demod_start(lf_fsk_demod_t *d, const protocol *p);
void lf_fsk_demod_stop(lf_fsk_demod_t *d);

// Starts over with the bits and the candidates. Call it when an unknown number of samples is missing.
void lf_fsk_demod_break(lf_fsk_demod_t *d);

// Returns true once it has a card, and writes p->data_size bytes to data
bool lf_fsk_demod_feed(lf_fsk_demod_t *d, uint16_t sample, uint8_t *data);
