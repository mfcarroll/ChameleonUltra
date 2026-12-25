#include "lf_fsk_demod.h"

#include <stddef.h>

// The mean contrast covers about this many bits
#define CONTRAST_BITS (64)
// A stream counts only if its mean contrast is at least this much of the other stream's
#define CONTRAST_MIN (0.95f)

bool lf_fsk_demod_start(lf_fsk_demod_t *d, const protocol *p) {
    const lf_modulation_t *m = &p->mod;
    const bool invert = m->flags & LF_MODF_INVERT;
    const uint8_t div_0 = invert ? m->sub_div_1 : m->sub_div_0;
    const uint8_t div_1 = invert ? m->sub_div_0 : m->sub_div_1;
    for (uint8_t i = 0; i < LF_FRAME_STREAMS; i++) {
        d->fsk[i] = NULL;
    }
    // fsk_alloc() checks bit_cycles
    if (p->decode == NULL || p->data_size > LF_PROTOCOL_DATA_MAX || m->modulation != LF_MODULATION_FSK ||
            m->frame_bits == 0 || m->frame_bits > LF_FRAME_MAX_BITS || div_0 == div_1 || div_0 < 2 || div_1 < 2) {
        return false;
    }
    for (uint8_t i = 0; i < LF_FRAME_STREAMS; i++) {
        d->fsk[i] = fsk_alloc(m->bit_cycles);
        if (d->fsk[i] == NULL) {
            return false;
        }
        d->fsk[i]->dc_block = true;
        fsk_set_divisors(d->fsk[i], div_0, div_1);
        d->contrast[i] = 0.0f;
    }
    d->skip = m->bit_cycles / 2;
    lf_frame_check_start(&d->check, p);
    return true;
}

void lf_fsk_demod_stop(lf_fsk_demod_t *d) {
    for (uint8_t i = 0; i < LF_FRAME_STREAMS; i++) {
        fsk_free(d->fsk[i]);
        d->fsk[i] = NULL;
    }
}

void lf_fsk_demod_break(lf_fsk_demod_t *d) {
    lf_frame_check_start(&d->check, d->check.p);
}

// Feeds one stream. A stream near half a bit off reads some bits wrong, and a card's every frame repeats the same errors.
// Two such frames agree, and lf_frame_check_bit() would report them. Their bits mix the two subcarriers, so the mean
// contrast shows which stream to leave out.
static bool feed_stream(lf_fsk_demod_t *d, uint8_t i, uint16_t sample, uint8_t *data) {
    bool bit;
    if (!fsk_feed(d->fsk[i], sample, &bit)) {
        return false;
    }
    d->contrast[i] += (d->fsk[i]->contrast - d->contrast[i]) / CONTRAST_BITS;
    if (d->contrast[i] < CONTRAST_MIN * d->contrast[1 - i]) {
        lf_frame_check_break(&d->check, i);
        return false;
    }
    return lf_frame_check_bit(&d->check, i, bit, data);
}

bool lf_fsk_demod_feed(lf_fsk_demod_t *d, uint16_t sample, uint8_t *data) {
    d->check.cycles++;
    if (feed_stream(d, 0, sample, data)) {
        return true;
    }
    if (d->skip > 0) {
        d->skip--;
        return false;
    }
    return feed_stream(d, 1, sample, data);
}
