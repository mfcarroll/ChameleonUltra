#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "nrf_pwm.h"

// The largest frame: seven T5577 data blocks
#define LF_FRAME_MAX_BITS (224)
#define LF_FRAME_MAX_BYTES (LF_FRAME_MAX_BITS / 8)

typedef enum {
    LF_MODULATION_ASK = 1,
    LF_MODULATION_FSK = 2,
    LF_MODULATION_PSK = 3,
} lf_modulation_kind_t;

typedef enum {
    LF_ASK_NRZ = 0,         // one level per bit, undamped for a 1. T5577 direct is damped for a 1, see LF_MODF_INVERT
    LF_ASK_MANCHESTER = 1,  // the level changes in the middle of every bit
    LF_ASK_BIPHASE = 2,     // the level changes at the start of every bit, and in the middle of a 1
} lf_ask_coding_t;

typedef enum {
    LF_PSK_1 = 1,  // the phase flips when the bit differs from the one before
    LF_PSK_2 = 2,  // the phase flips at the start of every 1
    LF_PSK_3 = 3,  // the phase flips when a 1 follows a 0
} lf_psk_coding_t;

// Where an FSK bit ends. Every rule uses whole subcarrier periods.
typedef enum {
    LF_FSK_NEAREST = 0,  // at the period edge nearest the bit boundary, counted from the frame's start
    LF_FSK_CEIL = 1,     // at the first period edge at or past the boundary
    LF_FSK_FIXED = 2,    // after bit_cycles / divisor periods, rounded to the nearest whole number
    // As LF_FSK_NEAREST, and the frame lasts exactly frame_bits * bit_cycles. The periods of the 1 bits at its end make up
    // the difference: one is left out if the frame runs long, and then the last ones get a cycle more. A frame that ends
    // in a 0 keeps its length.
    LF_FSK_WHOLE_FRAME = 3,
} lf_fsk_edge_t;

// ASK NRZ and Manchester: swaps the two levels. ASK biphase: the level changes in the middle of a 0 instead of a 1,
// which is T5577 diphase. FSK: swaps the two divisors. PSK: starts at the other phase.
#define LF_MODF_INVERT (0x01)
// Writes the frame twice and carries the level or the phase over. These frames need it, or the repeat starts at the
// wrong level: biphase with an odd number of level changes, PSK2 with an odd number of ones, and PSK3 with an odd number
// of ones that follow a 0. The bit before the frame's first one is its last.
#define LF_MODF_TWICE (0x02)
// Plays the T5577 sequence terminator in front of the frame. It adds LF_TERMINATOR_BITS bit periods to the waveform.
// Manchester without the two flags above can have it, and so can NRZ with LF_MODF_INVERT and FSK without LF_MODF_TWICE.
// lf_wave_render() refuses it for the rest. The T5577 datasheet calls it unsuitable for biphase and PSK.
#define LF_MODF_TERMINATOR (0x04)
#define LF_TERMINATOR_BITS (4)
// The card's readers use a field of 134.2 kHz, not 125 kHz. bit_cycles stays the card's own rate, such as 32 for FDX-B.
// Each carrier cycle then plays as LF_TICKS_PER_CYCLE_134 ticks of 16 MHz. That is 134.45 kHz, 0.19 % fast.
#define LF_MODF_CARRIER_134 (0x08)
#define LF_TICKS_PER_CYCLE_134 (119)
// A trimmed waveform at 125 kHz: ticks of 16 MHz per carrier cycle
#define LF_TICKS_PER_CYCLE_TRIM (128)
// The FSK edge rule, in bits 4 and 5
#define LF_MODF_FSK_EDGE_SHIFT (4)
#define LF_MODF_FSK_EDGE(flags) ((lf_fsk_edge_t)(((flags) >> LF_MODF_FSK_EDGE_SHIFT) & 0x03))
#define LF_MODF_FSK_EDGE_SET(edge) ((edge) << LF_MODF_FSK_EDGE_SHIFT)

// How a frame goes on the air. One carrier cycle is 8 us at 125 kHz, or 7.44 us with LF_MODF_CARRIER_134.
typedef struct {
    uint8_t modulation;   // lf_modulation_kind_t
    uint8_t coding;       // lf_ask_coding_t or lf_psk_coding_t. 0 for FSK
    uint8_t bit_cycles;   // carrier cycles per bit: 64 for RF/64
    uint8_t sub_div_0;    // FSK: carrier cycles per subcarrier period in a 0. PSK: the same for every bit. ASK: 0
    uint8_t sub_div_1;    // FSK: carrier cycles per subcarrier period in a 1. Otherwise 0
    uint8_t flags;        // LF_MODF_*
    uint16_t frame_bits;  // 1 to LF_FRAME_MAX_BITS
} lf_modulation_t;

_Static_assert(sizeof(lf_modulation_t) == 8, "lf_modulation_t has padding");

typedef struct {
    nrf_pwm_values_wave_form_t *v;  // in: where the entries go. NULL to only count them
    uint16_t cap;                   // in: entries that fit in v
    uint8_t ticks_per_cycle;        // in: PWM ticks per carrier cycle, from lf_wave_ticks_per_cycle()
    uint8_t psk_periods;            // in: subcarrier periods per PSK entry, from lf_wave_psk_periods(). 0: a whole bit
    int32_t trim_ticks;             // in: ticks to take out of the waveform, from lf_wave_trim_ticks(). < 0: to add
    uint32_t nominal_ticks;         // in: `ticks` of the same waveform without a trim. Only a trim needs it
    uint16_t n;                     // out: entries written
    uint16_t repeats;               // out: extra plays of each entry
    uint16_t longest;               // out: the largest counter_top
    uint32_t ticks;                 // out: the waveform's length in PWM ticks, with the repeats
    uint32_t remainder;             // only the modulators use it: the trim's rounding, carried from entry to entry
} lf_wave_t;

// Each function writes one frame's waveform. The frame holds frame_bits bits, starting at the most significant bit of
// frame[0]. They return false if the description is invalid or the waveform doesn't fit.
bool lf_mod_ask(const lf_modulation_t *m, const uint8_t *frame, lf_wave_t *w);
bool lf_mod_fsk(const lf_modulation_t *m, const uint8_t *frame, lf_wave_t *w);
bool lf_mod_psk(const lf_modulation_t *m, const uint8_t *frame, lf_wave_t *w);

// Calls the function above that matches m->modulation
bool lf_wave_render(const lf_modulation_t *m, const uint8_t *frame, lf_wave_t *w);

// The ticks_per_cycle for this description, which also decides the PWM's base clock: LF_TICKS_PER_CYCLE_134 at 16 MHz with
// LF_MODF_CARRIER_134, else 8 at 1 MHz for PSK and 1 at 125 kHz for ASK and FSK. A trimmed waveform always plays at
// 16 MHz, with LF_TICKS_PER_CYCLE_TRIM unless the description has LF_MODF_CARRIER_134.
uint8_t lf_wave_ticks_per_cycle(const lf_modulation_t *m, bool trimmed);

// The fewest subcarrier periods per PSK entry that fit `cap` entries, for lf_wave_t's psk_periods. A trim is finer with
// fewer periods. The result leaves room for the copies that lf_wave_sequence() writes behind the waveform. Returns 0 for
// ASK and FSK, and if the periods don't divide a bit.
uint8_t lf_wave_psk_periods(const lf_modulation_t *m, uint16_t cap);

// The furthest a trim goes, in tenths of a ppm
#define LF_TRIM_MAX_PPM10 (320000)

// The trim_ticks that match a reader's carrier. ppm10 is that carrier against 125 kHz, or against 134.2 kHz with
// LF_MODF_CARRIER_134, by this unit's clock and in tenths of a ppm. `nominal` is the waveform rendered without a trim, and
// needs no buffer. The result is a multiple of the plays per entry. It falls short of ppm10 if counter_top or the 32-bit
// remainder can't hold more. Only entries of more than 247 cycles or very long raw frames get there.
int32_t lf_wave_trim_ticks(const lf_modulation_t *m, const lf_wave_t *nominal, int32_t ppm10);
