#include "lf_ask_demod.h"

// Noise spikes come one to three at a time, thousands of carrier cycles apart. A card with a higher bit rate also makes
// intervals that are too short, but all the time. These numbers tell the two apart.
#define SHORT_STEP (8)
#define SHORT_LIMIT (32)

bool lf_ask_demod_start(lf_ask_demod_t *d, const protocol *p) {
    const lf_modulation_t *m = &p->mod;
    if (p->decode == NULL || p->data_size > LF_PROTOCOL_DATA_MAX || m->modulation != LF_MODULATION_ASK ||
            (m->coding != LF_ASK_MANCHESTER && m->coding != LF_ASK_BIPHASE) || m->bit_cycles == 0 ||
            m->frame_bits == 0 || m->frame_bits > LF_FRAME_MAX_BITS) {
        return false;
    }
    lf_frame_check_start(&d->check, p);
    d->mid_bit = false;
    d->held_count = 0;
    d->short_level = 0;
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

// Adds `count` bits to a stream, the first one in the most significant place
static bool add_bits(lf_ask_demod_t *d, uint8_t stream, uint8_t bits, uint8_t count, uint8_t *data) {
    while (count > 0) {
        count--;
        if (lf_frame_check_bit(&d->check, stream, (bits >> count) & 1u, data)) {
            return true;
        }
    }
    return false;
}

// Handles an interval that is too long for Manchester, such as the silence between two frames of a Proxmark3 simulation.
// The frame before it may lack its last bit and the frame after it its first bits. Only one value fits each of them,
// because any other would have made a rising edge.
static bool manchester_silence(lf_ask_demod_t *d, uint8_t stream, bool mid_bit_after, uint8_t *data) {
    if (add_bits(d, stream, 0x1, 1, data)) {
        return true;
    }
    lf_frame_check_break(&d->check, stream);
    return mid_bit_after ? add_bits(d, stream, 0x2, 2, data) : add_bits(d, stream, 0x1, 1, data);
}

static bool demod_interval(lf_ask_demod_t *d, uint32_t interval, uint8_t *data) {
    const lf_modulation_t *m = &d->check.p->mod;
    const bool terminator = m->flags & LF_MODF_TERMINATOR;
    const bool biphase = m->coding == LF_ASK_BIPHASE;
    // This rounds to the nearest half bit. An interval can be up to a quarter of a bit off.
    const uint32_t half_bits = (4u * interval + m->bit_cycles) / (2u * m->bit_cycles);
    const bool toggle = half_bits % 2;
    bool found = false;

    d->check.cycles += interval;
    for (uint8_t i = 0; i < LF_FRAME_STREAMS && !found; i++) {
        const bool mid_bit = d->mid_bit != (i == 1);
        uint8_t bits = 0;
        uint8_t count = 0;
        if (half_bits <= 5) {
            count = biphase ? biphase_bits(mid_bit, (uint8_t)half_bits, &bits)
                    : manchester_bits(mid_bit, (uint8_t)half_bits, terminator, &bits);
        }
        if (count > 0) {
            // Inverting all three bits is fine, because add_bits() only reads `count` of them
            found = add_bits(d, i, biphase && (m->flags & LF_MODF_INVERT) ? (uint8_t)~bits : bits, count, data);
        } else if (!biphase && half_bits > 4) {
            found = manchester_silence(d, i, mid_bit != toggle, data);
        } else {
            lf_frame_check_break(&d->check, i);
        }
    }
    d->mid_bit = d->mid_bit != toggle;
    return found;
}

// Whether an interval is too short to be whole. A card's rising edges are at least a bit apart.
static bool is_short(const lf_ask_demod_t *d, uint32_t interval) {
    return 4 * interval < 3u * d->check.p->mod.bit_cycles;
}

// How far an interval is from the nearest of 2, 3 and 4 half bits, in half cycles
static uint32_t interval_error(const lf_ask_demod_t *d, uint32_t interval) {
    const uint32_t bit_cycles = d->check.p->mod.bit_cycles;
    uint32_t half_bits = (4 * interval + bit_cycles) / (2 * bit_cycles);
    half_bits = half_bits < 2 ? 2 : half_bits > 4 ? 4 : half_bits;
    const uint32_t nearest = half_bits * bit_cycles;
    return 2 * interval > nearest ? 2 * interval - nearest : nearest - 2 * interval;
}

// A noise spike on the comparator adds an edge, which splits an interval in two. This function joins the two again if one
// is shorter than three quarters of a bit. The short one joins the next interval if that is short too. Otherwise it joins
// the neighbour that leaves both intervals closer to 2, 3 or 4 half bits.
// A split near the middle of a long interval leaves no short part. The reader then takes both parts as they are.
bool lf_ask_demod_feed(lf_ask_demod_t *d, uint16_t interval, uint8_t *data) {
    uint32_t *held = d->held;
    if (!is_short(d, interval)) {
        d->short_level -= d->short_level > 0;
    } else if (d->short_level + SHORT_STEP <= SHORT_LIMIT) {
        d->short_level += SHORT_STEP;
    } else {
        // Too many short intervals: this isn't a card of the reader's bit rate
        lf_frame_check_break(&d->check, 0);
        lf_frame_check_break(&d->check, 1);
    }

    if (d->held_count == 0) {
        held[0] = interval;
        d->held_count = 1;
        return false;
    }
    if (d->held_count == 1) {
        if (is_short(d, held[0])) {
            held[0] += interval;
            return false;
        }
        if (is_short(d, interval)) {
            held[1] = interval;
            d->held_count = 2;
            return false;
        }
        const uint32_t whole = held[0];
        held[0] = interval;
        return demod_interval(d, whole, data);
    }

    const uint32_t joined = held[1] + interval;
    if (is_short(d, joined)) {
        held[1] = joined;
        return false;
    }
    uint32_t whole = held[0];
    if (!is_short(d, interval) && interval_error(d, whole + held[1]) + interval_error(d, interval) <=
            interval_error(d, whole) + interval_error(d, joined)) {
        whole += held[1];
        held[0] = interval;
    } else {
        held[0] = joined;
    }
    d->held_count = 1;
    return demod_interval(d, whole, data);
}
