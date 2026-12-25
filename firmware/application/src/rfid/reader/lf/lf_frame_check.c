#include "lf_frame_check.h"

#include <string.h>

#include "utils/lf_bits.h"

// Two decodes this close to one frame length apart come from separate frames. The slack covers a start position that
// differs between the two streams and a card whose clock isn't exact.
#define SEPARATE_FRAME_SLACK_BITS (2)
// A candidate that no other frame confirms gives way to a new one after this many frame lengths
#define CANDIDATE_FRAMES (3)
// Room for a wrong candidate to expire and for two good frames after it
#define TIMEOUT_FRAMES (8)
#define CARRIER_CYCLES_PER_MS (125)

static uint32_t frame_cycles(const protocol *p) {
    const uint16_t extra_bits = (p->mod.flags & LF_MODF_TERMINATOR) ? LF_TERMINATOR_BITS : 0;
    return (uint32_t)(p->mod.frame_bits + extra_bits) * p->mod.bit_cycles;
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

// Whether an earlier frame, from either stream, decoded to the same card
static bool confirmed(const lf_frame_check_t *c, const uint8_t *card) {
    const uint32_t separate = (uint32_t)c->p->mod.frame_bits * c->p->mod.bit_cycles;
    const uint32_t slack = (uint32_t)SEPARATE_FRAME_SLACK_BITS * c->p->mod.bit_cycles;
    for (uint8_t i = 0; i < LF_FRAME_STREAMS; i++) {
        const lf_frame_stream_t *s = &c->stream[i];
        if (s->has_candidate && c->cycles - s->candidate_cycles + slack >= separate &&
                memcmp(s->candidate, card, c->p->data_size) == 0) {
            return true;
        }
    }
    return false;
}

bool lf_frame_check_bit(lf_frame_check_t *c, uint8_t stream, bool bit, uint8_t *data) {
    lf_frame_stream_t *s = &c->stream[stream];
    uint8_t card[LF_PROTOCOL_DATA_MAX] = {0};
    push(s, c->p->mod.frame_bits, bit);
    if (s->count < c->p->mod.frame_bits || !lf_protocol_search(c->p, s->bits, c->p->mod.frame_bits, card)) {
        return false;
    }
    if (confirmed(c, card)) {
        memcpy(data, card, c->p->data_size);
        return true;
    }
    // Keep the older candidate for a while. Bits that decode to a second card in every frame would otherwise replace the
    // first one each time, and neither would be confirmed.
    if (!s->has_candidate || c->cycles - s->candidate_cycles > CANDIDATE_FRAMES * frame_cycles(c->p)) {
        memcpy(s->candidate, card, c->p->data_size);
        s->candidate_cycles = c->cycles;
        s->has_candidate = true;
    }
    return false;
}

uint32_t lf_frame_timeout_ms(const protocol *p, uint32_t min_ms) {
    const uint32_t ms = TIMEOUT_FRAMES * frame_cycles(p) / CARRIER_CYCLES_PER_MS;
    return ms > min_ms ? ms : min_ms;
}
