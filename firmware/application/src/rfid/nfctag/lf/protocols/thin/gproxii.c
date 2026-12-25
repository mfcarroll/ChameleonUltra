#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// G-Prox II, also sold as Guardall: ASK biphase at RF/64, 96 bits
//   bits 0 to 5    preamble 111110
//   bits 6 to 95   the 72 bits of the slot data, with a 0 after every four of them
// The slot data, which goes out with the least significant bit of each byte first:
//   byte 0         key. On the air, the other bytes are XORed with it
//   byte 1         card length in the upper six bits, then two check bits that nobody has worked out
//   bytes 2 to 3   profile, 0x0100 on the cards Proxmark makes
//   bytes 4 to 8   the Wiegand bits, starting at the most significant bit of byte 4
#define GPROXII_DATA_SIZE (9)
#define GPROXII_PREAMBLE (0x3E)
#define GPROXII_PREAMBLE_BITS (6)
#define GPROXII_WIEGAND_POS (32)

// Where the frame holds a bit of the slot data. The zeros between the groups of four aren't counted in `bit`.
static uint16_t gproxii_frame_pos(uint16_t bit) {
    return (uint16_t)(GPROXII_PREAMBLE_BITS + bit + bit / 4);
}

static uint8_t gproxii_ones(const uint8_t *data, uint8_t pos, uint8_t count) {
    uint8_t ones = 0;
    for (uint8_t i = 0; i < count; i++) {
        ones += lf_bit_get(data, pos + i);
    }
    return ones;
}

// The first half of a 26 or 36-bit card has an even number of ones, and the second half an odd number. The parity of a
// 40-bit card isn't checked, because only Proxmark's encoder describes it.
static bool gproxii_valid(const uint8_t *data) {
    const uint8_t length = data[1] >> 2;
    if (length == 26 || length == 36) {
        const uint8_t half = length / 2;
        return gproxii_ones(data, GPROXII_WIEGAND_POS, half) % 2 == 0 &&
               gproxii_ones(data, GPROXII_WIEGAND_POS + half, half) % 2 == 1;
    }
    return length == 40;
}

static bool gproxii_encode(const uint8_t *data, uint8_t *frame) {
    if (!gproxii_valid(data)) {
        return false;
    }
    lf_bits_set(frame, 0, GPROXII_PREAMBLE_BITS, GPROXII_PREAMBLE);
    for (uint16_t i = 0; i < GPROXII_DATA_SIZE * 8; i++) {
        const uint8_t byte = i < 8 ? data[0] : data[i / 8] ^ data[0];
        lf_bit_set(frame, gproxii_frame_pos(i), (byte >> (i % 8)) & 1);
    }
    return true;
}

static bool gproxii_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, GPROXII_PREAMBLE_BITS) != GPROXII_PREAMBLE) {
        return false;
    }
    uint8_t card[GPROXII_DATA_SIZE] = {0};
    for (uint16_t i = 0; i < GPROXII_DATA_SIZE * 8; i++) {
        const uint16_t pos = gproxii_frame_pos(i);
        card[i / 8] |= (uint8_t)(lf_bit_get(frame, pos) << (i % 8));
        if (i % 4 == 3 && lf_bit_get(frame, pos + 1)) {
            return false;
        }
    }
    for (uint8_t i = 1; i < GPROXII_DATA_SIZE; i++) {
        card[i] ^= card[0];
    }
    if (!gproxii_valid(card)) {
        return false;
    }
    memcpy(data, card, GPROXII_DATA_SIZE);
    return true;
}

// Key 141, 26 bits, facility code 123, card 1337
static const uint8_t gproxii_factory_data[GPROXII_DATA_SIZE] = {0x8D, 0x68, 0x01, 0x00, 0x3D, 0x82, 0x9C, 0xC0, 0x00};

const protocol gproxii = {
    .tag_type = TAG_TYPE_GPROXII,
    .data_size = GPROXII_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_ASK,
        .coding = LF_ASK_BIPHASE,
        .bit_cycles = 64,
        .flags = LF_MODF_TWICE,
        .frame_bits = 96,
    },
    .encode = gproxii_encode,
    .decode = gproxii_decode,
    .three_frames = true,
    .timeout_frames = 30,
    .factory_data = gproxii_factory_data,
};
