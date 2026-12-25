#include "lf_fsk_demod.h"

#include <stddef.h>

bool lf_fsk_demod_start(lf_fsk_demod_t *d, const protocol *p) {
    const lf_modulation_t *m = &p->mod;
    const bool invert = m->flags & LF_MODF_INVERT;
    const uint8_t div_0 = invert ? m->sub_div_1 : m->sub_div_0;
    const uint8_t div_1 = invert ? m->sub_div_0 : m->sub_div_1;
    for (uint8_t i = 0; i < LF_FRAME_STREAMS; i++) {
        d->fsk[i] = NULL;
    }
    // fsk_alloc() refuses a bit that is too long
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
    for (uint8_t i = 0; i < LF_FRAME_STREAMS; i++) {
        lf_frame_check_break(&d->check, i);
    }
}

bool lf_fsk_demod_feed(lf_fsk_demod_t *d, uint16_t sample, uint8_t *data) {
    bool bit;
    d->check.cycles++;
    if (fsk_feed(d->fsk[0], sample, &bit) && lf_frame_check_bit(&d->check, 0, bit, data)) {
        return true;
    }
    if (d->skip > 0) {
        d->skip--;
        return false;
    }
    return fsk_feed(d->fsk[1], sample, &bit) && lf_frame_check_bit(&d->check, 1, bit, data);
}
