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
// Room for a wrong candidate to expire and for two good frames after it
#define TIMEOUT_FRAMES (8)
#define CARRIER_CYCLES_PER_MS (125)

// The longest time from one frame to the next, in carrier cycles
static uint32_t frame_cycles(const lf_modulation_t *m) {
    const uint16_t extra_bits = (m->flags & LF_MODF_TERMINATOR) ? LF_TERMINATOR_BITS : 0;
    return (uint32_t)(m->frame_bits + extra_bits) * m->bit_cycles;
}

// Whether `cycles` is close to one or more times `period`
static bool is_multiple(uint32_t cycles, uint32_t period, uint32_t slack) {
    return cycles + slack >= period && (cycles + slack) % period <= 2 * slack;
}

void lf_frame_check_start(lf_frame_check_t *c, const protocol *p) {
    memset(c, 0, sizeof(*c));
    c->p = p;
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

// Whether two frames of this card can be `apart` carrier cycles apart
static bool can_repeat(const protocol *p, const uint8_t *card, uint32_t apart) {
    lf_modulation_t described = p->mod;
    if (p->describe != NULL && !p->describe(card, &described)) {
        return false;
    }
    const lf_modulation_t *m = &described;
    const uint32_t slack = (uint32_t)FRAME_SLACK_BITS * m->bit_cycles;
    const bool manchester = m->modulation == LF_MODULATION_ASK && m->coding == LF_ASK_MANCHESTER;
    const uint32_t silence = manchester ? PM3_SILENCE_BITS * m->bit_cycles : 0;
    // A type with the T5577 terminator can also be on a card that doesn't send it
    const uint32_t without_terminator = (uint32_t)m->frame_bits * m->bit_cycles;
    const uint32_t with_terminator = frame_cycles(m);
    return is_multiple(apart, without_terminator, slack) || is_multiple(apart, with_terminator, slack) ||
           is_multiple(apart, without_terminator + silence, slack) ||
           is_multiple(apart, with_terminator + silence, slack);
}

// Whether an earlier frame, from either stream, decoded to the same card. A card repeats its frame, so the two must be a
// whole number of repeats apart. That refuses a longer card of another type that happens to hold a valid frame.
static bool confirmed(const lf_frame_check_t *c, const uint8_t *card) {
    for (uint8_t i = 0; i < LF_FRAME_STREAMS; i++) {
        const lf_frame_stream_t *s = &c->stream[i];
        if (s->has_candidate && memcmp(s->candidate, card, c->p->data_size) == 0 &&
                can_repeat(c->p, card, c->cycles - s->candidate_cycles)) {
            return true;
        }
    }
    return false;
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
    if (confirmed(c, card)) {
        memcpy(data, card, c->p->data_size);
        return true;
    }
    // Keep an older candidate that is another card for a while. Bits that decode to a second card in every frame would
    // otherwise replace the first one each time, and neither would be confirmed. The same card at a distance that
    // confirmed() refused starts over. If it didn't, several repeats of a longer card could add up to a distance that fits.
    if (!s->has_candidate || memcmp(s->candidate, card, c->p->data_size) == 0 ||
            c->cycles - s->candidate_cycles > CANDIDATE_FRAMES * frame_cycles(&c->p->mod)) {
        memcpy(s->candidate, card, c->p->data_size);
        s->candidate_cycles = c->cycles;
        s->has_candidate = true;
    }
    return false;
}

uint32_t lf_frame_timeout_ms(const protocol *p, uint32_t min_ms) {
    const uint32_t ms = TIMEOUT_FRAMES * frame_cycles(&p->mod) / CARRIER_CYCLES_PER_MS;
    return ms > min_ms ? ms : min_ms;
}
