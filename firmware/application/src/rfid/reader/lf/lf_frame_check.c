#include "lf_frame_check.h"

#include <stddef.h>
#include <string.h>

#include "utils/lf_bits.h"

// How far the time between two frames of one card may be from a whole number of frame lengths. It covers the half bit
// between the two streams and a card whose clock isn't exact.
#define FRAME_SLACK_BITS (2)
// Proxmark3's ASK Manchester simulation plays this many bits of silence before every frame
#define PM3_SILENCE_BITS (8)
// A candidate that no other frame confirms gives way to a new one after this many frame lengths
#define CANDIDATE_FRAMES (3)
// Room for a wrong candidate to expire and for two good frames after it. A type with three_frames can need all of it.
#define TIMEOUT_FRAMES (8)
#define CARRIER_CYCLES_PER_MS (125)
// 16 MHz ticks in one cycle of this reader's 125 kHz carrier. LF_TICKS_PER_CYCLE_134 is its counterpart at 134.2 kHz.
#define TICKS_PER_CYCLE_125 (128)

// The longest time from one frame to the next, in carrier cycles
static uint32_t frame_cycles(const lf_modulation_t *m) {
    const uint16_t extra_bits = (m->flags & LF_MODF_TERMINATOR) ? LF_TERMINATOR_BITS : 0;
    return (uint32_t)(m->frame_bits + extra_bits) * m->bit_cycles;
}

// How many times `period` fits in `cycles`, or 0 if `cycles` isn't close to a multiple of it
static uint32_t multiple(uint32_t cycles, uint32_t period, uint32_t slack) {
    return (cycles + slack) % period <= 2 * slack ? (cycles + slack) / period : 0;
}

static uint32_t greatest_common_divisor(uint32_t a, uint32_t b) {
    while (b != 0) {
        const uint32_t rest = a % b;
        a = b;
        b = rest;
    }
    return a;
}

void lf_frame_check_start(lf_frame_check_t *c, const protocol *p) {
    memset(c, 0, sizeof(*c));
    c->p = p;
    c->min_frames = 2;
}

void lf_frame_check_break(lf_frame_check_t *c, uint8_t stream) {
    c->stream[stream].count = 0;
}

// Shifts the stream by one bit and puts the new bit in the frame's last position
static void push(lf_frame_stream_t *s, uint16_t frame_bits, bool bit) {
    const uint8_t last = (uint8_t)((frame_bits - 1) / 8);
    for (uint8_t i = 0; i < last; i++) {
        s->bits[i] = (uint8_t)(s->bits[i] << 1 | s->bits[i + 1] >> 7);
    }
    s->bits[last] = (uint8_t)(s->bits[last] << 1);
    lf_bit_set(s->bits, frame_bits - 1, bit);
    if (s->count < frame_bits) {
        s->count++;
    }
}

// How many repeats of this card fit in `apart` carrier cycles, or 0 if it isn't a whole number. Long cards return 1 for any
// whole number.
static uint32_t repeats_in(const protocol *p, const uint8_t *card, uint32_t apart) {
    lf_modulation_t described = p->mod;
    if (p->describe != NULL && !p->describe(card, &described)) {
        return 0;
    }
    const lf_modulation_t *m = &described;
    const uint32_t slack = (uint32_t)FRAME_SLACK_BITS * m->bit_cycles;
    const bool manchester = m->modulation == LF_MODULATION_ASK && m->coding == LF_ASK_MANCHESTER;
    const uint32_t silence = manchester ? PM3_SILENCE_BITS * m->bit_cycles : 0;
    // A Chameleon plays LF_MODF_CARRIER_134 from its own clock, so its frames are shorter in this reader's cycles. A card
    // that takes its clock from the field sends the full length. From 14 repeats on, the two lengths can't be told apart,
    // so a gap that long can count one repeat too few.
    const uint32_t ticks = m->flags & LF_MODF_CARRIER_134 ? LF_TICKS_PER_CYCLE_134 : TICKS_PER_CYCLE_125;
    // A type with the T5577 terminator can also be on a card that doesn't send it
    const uint32_t periods[] = {
        (uint32_t)m->frame_bits * m->bit_cycles,
        frame_cycles(m),
        (uint32_t)m->frame_bits * m->bit_cycles + silence,
        frame_cycles(m) + silence,
        frame_cycles(m) * ticks / TICKS_PER_CYCLE_125,
    };
    for (uint8_t i = 0; i < sizeof(periods) / sizeof(periods[0]); i++) {
        const uint32_t repeats = multiple(apart, periods[i], slack);
        if (repeats > 0) {
            // No card is long enough to hold two of the longest frames, so any whole number of repeats will do for them
            return 2 * m->frame_bits > LF_FRAME_MAX_BITS ? 1 : repeats;
        }
    }
    return 0;
}

// The greatest common divisor of the numbers of repeats between the candidate's frames, now that `card` came again. 0 if
// it isn't the same card, or not a whole number of repeats later.
static uint32_t repeats_between(const lf_frame_check_t *c, const lf_frame_stream_t *s, const uint8_t *card) {
    if (!s->has_candidate || memcmp(s->candidate, card, c->p->data_size) != 0) {
        return 0;
    }
    const uint32_t repeats = repeats_in(c->p, card, c->cycles - s->candidate_cycles);
    return repeats == 0 ? 0 : greatest_common_divisor(repeats, s->candidate_repeats);
}

bool lf_frame_check_bit(lf_frame_check_t *c, uint8_t stream, bool bit, uint8_t *data) {
    lf_frame_stream_t *s = &c->stream[stream];
    push(s, c->p->mod.frame_bits, bit);
    if (s->count < c->p->mod.frame_bits) {
        return false;
    }
    uint8_t card[LF_PROTOCOL_DATA_MAX] = {0};
    if (!lf_protocol_search(c->p, s->bits, c->p->mod.frame_bits, card)) {
        return false;
    }
    // A card repeats its frame, so the frames must be a whole number of repeats apart. That refuses most longer cards
    // of another type that hold a valid frame, but not EM410x Electra. Its 128 bits start with an EM410x frame of 64,
    // which comes again after two EM410x repeats, never after one. So accept two frames in a row, or more frames whose
    // distances have no common divisor.
    for (uint8_t i = 0; i < LF_FRAME_STREAMS; i++) {
        lf_frame_stream_t *first = &c->stream[i];
        if (repeats_between(c, first, card) == 1 && first->candidate_frames + 1 >= c->min_frames) {
            if (!c->p->three_frames || first->confirmed) {
                memcpy(data, card, c->p->data_size);
                return true;
            }
            // A common divisor of 1 lets the third frame come any whole number of repeats later
            first->confirmed = true;
            first->candidate_repeats = 1;
            first->candidate_cycles = c->cycles;
            return false;
        }
    }
    // Both streams can decode the same frame, half a bit apart. If the other stream has just used this frame to confirm this
    // stream's candidate, keep the candidate. Starting it over here would repeat with every frame.
    if (s->confirmed && memcmp(s->candidate, card, c->p->data_size) == 0 &&
            c->cycles - s->candidate_cycles <= (uint32_t)FRAME_SLACK_BITS * c->p->mod.bit_cycles) {
        return false;
    }
    // Keep an older candidate that is another card for a while. Bits that decode to a second card in every frame would
    // otherwise replace the first one each time, and neither would be confirmed. The same card at a distance that
    // isn't a whole number of repeats starts over. If it didn't, several repeats of a longer card could add up to a
    // distance that fits.
    if (!s->has_candidate || memcmp(s->candidate, card, c->p->data_size) == 0 ||
            c->cycles - s->candidate_cycles > CANDIDATE_FRAMES * frame_cycles(&c->p->mod)) {
        const uint32_t repeats = repeats_between(c, s, card);
        s->candidate_frames = repeats == 0 ? 1 : s->candidate_frames < UINT8_MAX ? s->candidate_frames + 1 : UINT8_MAX;
        s->candidate_repeats = (uint16_t)repeats;
        memcpy(s->candidate, card, c->p->data_size);
        s->candidate_cycles = c->cycles;
        s->has_candidate = true;
        s->confirmed = false;
    } else {
        // The candidate now needs min_frames - 1 more frames without another card between them
        s->candidate_frames = 1;
    }
    return false;
}

uint32_t lf_frame_timeout_ms(const protocol *p, uint32_t min_ms) {
    const uint32_t frames = p->timeout_frames > 0 ? p->timeout_frames : TIMEOUT_FRAMES;
    const uint32_t ms = frames * frame_cycles(&p->mod) / CARRIER_CYCLES_PER_MS;
    return ms > min_ms ? ms : min_ms;
}
