#include "lf_ask_demod.h"

bool lf_ask_demod_start(lf_ask_demod_t *d, const protocol *p) {
    const lf_modulation_t *m = &p->mod;
    if (p->decode == NULL || p->data_size > LF_PROTOCOL_DATA_MAX || m->modulation != LF_MODULATION_ASK ||
            (m->coding != LF_ASK_MANCHESTER && m->coding != LF_ASK_BIPHASE) || m->bit_cycles == 0 ||
            m->frame_bits == 0 || m->frame_bits > LF_FRAME_MAX_BITS) {
        return false;
    }
    lf_frame_check_start(&d->check, p);
    d->mid_bit = false;
    return true;
}

// Finds the bits that become known at a rising edge, from the half bits since the previous one. The first bit is the most
// significant one. A 1 starts high and a 0 starts low. Returns the number of bits, or 0 if Manchester can't have this
// interval.
//
// The T5577 terminator holds the level for a whole bit, twice. From a bit boundary that makes intervals of 4 and 5 half
// bits. Counting the held bit as a 1 keeps the frame's bits after it in place.
static uint8_t manchester_bits(bool mid_bit, uint8_t half_bits, bool terminator, uint8_t *bits) {
    if (mid_bit) {
        switch (half_bits) {
            case 2:
                *bits = 0x0;
                return 1;
            case 3:
                *bits = 0x1;
                return 1;
            case 4:
                *bits = 0x2;
                return 2;
            default:
                return 0;
        }
    }
    switch (half_bits) {
        case 2:
            *bits = 0x1;
            return 1;
        case 3:
            *bits = 0x2;
            return 2;
        case 4:
            *bits = 0x3;
            return terminator ? 2 : 0;
        case 5:
            *bits = 0x6;
            return terminator ? 3 : 0;
        default:
            return 0;
    }
}

// Does for biphase what manchester_bits() does for Manchester. A 1 is a bit with a level change in its middle.
static uint8_t biphase_bits(bool mid_bit, uint8_t half_bits, uint8_t *bits) {
    switch (half_bits) {
        case 2:
            *bits = 0x1;
            return 1;
        case 3:
            *bits = mid_bit ? 0x0 : 0x1;
            return mid_bit ? 1 : 2;
        case 4:
            *bits = 0x0;
            return mid_bit ? 0 : 2;
        default:
            return 0;
    }
}

bool lf_ask_demod_feed(lf_ask_demod_t *d, uint16_t interval, uint8_t *data) {
    const lf_modulation_t *m = &d->check.p->mod;
    const bool terminator = m->flags & LF_MODF_TERMINATOR;
    const bool biphase = m->coding == LF_ASK_BIPHASE;
    // This rounds to the nearest half bit. An interval can be up to a quarter of a bit off.
    const uint32_t half_bits = (4u * interval + m->bit_cycles) / (2u * m->bit_cycles);
    bool found = false;

    d->check.cycles += interval;
    for (uint8_t i = 0; i < LF_FRAME_STREAMS; i++) {
        const bool mid_bit = d->mid_bit != (i == 1);
        uint8_t bits = 0;
        uint8_t count = 0;
        if (half_bits <= 5) {
            count = biphase ? biphase_bits(mid_bit, (uint8_t)half_bits, &bits)
                    : manchester_bits(mid_bit, (uint8_t)half_bits, terminator, &bits);
        }
        if (count == 0) {
            lf_frame_check_break(&d->check, i);
        }
        while (count > 0 && !found) {
            count--;
            const bool bit = (bits >> count) & 1u;
            found = lf_frame_check_bit(&d->check, i, bit != (biphase && (m->flags & LF_MODF_INVERT)), data);
        }
    }
    if (half_bits % 2) {
        d->mid_bit = !d->mid_bit;
    }
    return found;
}
