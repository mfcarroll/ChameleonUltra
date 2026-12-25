#include "lf_psk_demod.h"

#include <stddef.h>
#include <stdlib.h>
#include <string.h>

// The bit boundary is chosen again after this many bits
#define BLOCK_BITS (64)
// Most PSK types have no checksum, and in noise two wrong frames can agree. So wait for a third equal frame.
#define MIN_FRAMES (3)
// Keeps the strength of BLOCK_BITS bits of the longest type within 32 bits
#define STRENGTH_DIVISOR (16)

bool lf_psk_demod_supports(const protocol *p) {
    const lf_modulation_t *m = &p->mod;
    return p->decode != NULL && p->data_size <= LF_PROTOCOL_DATA_MAX && m->modulation == LF_MODULATION_PSK &&
           (m->coding == LF_PSK_1 || m->coding == LF_PSK_2) && m->sub_div_0 == 2 && m->bit_cycles % 2 == 0 &&
           m->bit_cycles >= LF_PSK_BIT_CYCLES_MIN && m->bit_cycles <= LF_PSK_BIT_CYCLES_MAX && m->frame_bits > 0 &&
           m->frame_bits <= LF_FRAME_MAX_BITS;
}

static void start(lf_psk_demod_t *d, const protocol *p) {
    memset(d, 0, sizeof(*d));
    lf_frame_check_start(&d->check, p);
    d->check.min_frames = MIN_FRAMES;
}

bool lf_psk_demod_start(lf_psk_demod_t *d, const protocol *p) {
    if (!lf_psk_demod_supports(p)) {
        return false;
    }
    start(d, p);
    return true;
}

void lf_psk_demod_break(lf_psk_demod_t *d) {
    start(d, d->check.p);
}

static uint8_t strongest_boundary(const lf_psk_demod_t *d) {
    uint8_t best = 0;
    for (uint8_t i = 1; i < d->check.p->mod.bit_cycles; i++) {
        if (d->strength[i] > d->strength[best]) {
            best = i;
        }
    }
    return best;
}

uint32_t lf_psk_demod_strength(const lf_psk_demod_t *d) {
    return d->strength[strongest_boundary(d)];
}

// Moves to the strongest bit boundary, unless it is close to the one in use
static void choose_boundary(lf_psk_demod_t *d) {
    const uint8_t bit_cycles = d->check.p->mod.bit_cycles;
    const uint8_t best = strongest_boundary(d);
    const uint8_t distance = (uint8_t)abs(best - d->boundary);
    const uint8_t moved = distance < bit_cycles - distance ? distance : (uint8_t)(bit_cycles - distance);
    if (!d->locked || moved > bit_cycles / 8) {
        d->boundary = best;
        d->locked = true;
        d->has_phase = false;
        lf_frame_check_break(&d->check, 0);
    }
    // Old samples fade out
    for (uint8_t i = 0; i < bit_cycles; i++) {
        d->strength[i] /= 2;
    }
}

static bool end_bit(lf_psk_demod_t *d, uint8_t *data) {
    const bool phase = d->sum > 0;
    const bool psk2 = d->check.p->mod.coding == LF_PSK_2;
    // PSK1's start phase is unknown, so its bits may all be inverted. lf_frame_check_bit() tries both.
    const bool bit = psk2 ? phase != d->phase : phase;
    const bool known = !psk2 || d->has_phase;
    d->phase = phase;
    d->has_phase = true;
    return known && lf_frame_check_bit(&d->check, 0, bit, data);
}

bool lf_psk_demod_feed(lf_psk_demod_t *d, uint16_t sample, uint8_t *data) {
    d->check.cycles++;
    // One subcarrier period is two samples. Flipping every second sample turns the subcarrier into a level whose sign is
    // the phase. The second difference removes the carrier's own level and its drift.
    int32_t value = (int32_t)sample - 2 * d->last[0] + d->last[1];
    d->last[1] = d->last[0];
    d->last[0] = (int16_t)sample;
    if (d->samples < 2) {
        value = 0;
    }
    if (d->samples % 2) {
        value = -value;
    }
    d->samples++;

    const uint8_t at = d->at;
    d->sum += value - d->filtered[at];
    d->filtered[at] = (int16_t)value;
    d->strength[at] += (uint32_t)abs(d->sum) / STRENGTH_DIVISOR;
    d->at++;

    const bool found = d->locked && at == d->boundary && end_bit(d, data);
    if (d->at == d->check.p->mod.bit_cycles) {
        d->at = 0;
        if (++d->block_bits == BLOCK_BITS) {
            d->block_bits = 0;
            choose_boundary(d);
        }
    }
    return found;
}
