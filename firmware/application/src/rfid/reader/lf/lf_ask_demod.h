#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "lf_frame_check.h"

// Demodulates ASK Manchester and biphase from the time between rising edges of the antenna's comparator
typedef struct {
    lf_frame_check_t check;
    // Whether the last edge was in the middle of a bit, for stream 0. Stream 1 assumes the opposite.
    bool mid_bit;
    // The intervals that lf_ask_demod_feed() hasn't used yet. The second is too short to be whole.
    uint32_t held[2];
    uint8_t held_count;
    uint8_t short_level;  // rises with each interval that is too short, and falls with each other one
} lf_ask_demod_t;

// Returns false if this reader can't read the type
bool lf_ask_demod_start(lf_ask_demod_t *d, const protocol *p);

// Takes the carrier cycles since the previous rising edge. Returns true once it has a card, and writes p->data_size
// bytes to data. It uses an interval once it has the next one.
bool lf_ask_demod_feed(lf_ask_demod_t *d, uint16_t interval, uint8_t *data);
