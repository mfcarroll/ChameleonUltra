#pragma once

// Keeps a card that drives the antenna in phase with the reader's carrier while it plays. If the reader turns its field
// off and on, its new carrier has another phase, and the driven signal can then cancel at the reader.
// A driven card has LF_MOD on while the driver's pin is low. That load empties LF_RSSI's detector of the card's own
// signal, so samples behind each edge show the reader's carrier alone. Once in a frame, this takes a few samples and makes
// up for the difference in one PWM period, which gets up to 4 us longer or shorter. The PWM never stops, and nothing else
// changes in the signal. Without a field, the card plays on as it was.

#include <stdbool.h>
#include <stdint.h>

// The phase of a frame's start, in 16 MHz ticks after a crest of the carrier on LF_RSSI. A carrier cycle is 128 ticks.
// What the reader hears of the driver repeats every 64 ticks. On one Ultra at a Proxmark3 the signal was weakest at 32 and
// 96 at one seat, and at 48 and 112 at another.
#define LF_DRIVE_PHASE (64u)

// After lf_carrier_start_loop(). The carrier runs at ppm10.
void lf_drive_phase_begin(uint16_t entries, uint32_t frame_ticks, int32_t ppm10);
// Before anything stops the PWM or writes the buffer. Safe to call without a begin.
void lf_drive_phase_end(void);
// The next step. lf_carrier_look.c calls this from its timer's interrupt. Each step is short, because NFC's interrupts wait
// for it.
void lf_drive_phase_step(void);

// TEST BUILD ONLY: what the looks did, for command 5071
typedef struct {
    uint32_t looks;       // sample runs that ended
    uint32_t unsampled;   // looks skipped: no room in the frame, or the SAADC was away
    uint32_t few;         // fewer than MIN_SAMPLES clear samples, or no fit
    uint32_t low_level;
    uint32_t low_ripple;
    uint32_t rest;        // the fit left too much
    uint32_t in_tolerance;
    uint32_t shifts;
    uint32_t no_room;     // no period left in the frame for the shift
    uint32_t late;        // a write came too late, and the looks stopped until the next pause
    uint32_t after_ok;    // looks right after a shift that were within the tolerance
    uint32_t after_bad;   // and those that weren't
    uint32_t sum_abs;     // of all shifts, in ticks
    uint32_t last_level;
    uint32_t last_ripple;
    int32_t last_error;   // in ticks
} lf_drive_phase_counters_t;
void lf_drive_phase_counters(lf_drive_phase_counters_t *c, bool clear);
