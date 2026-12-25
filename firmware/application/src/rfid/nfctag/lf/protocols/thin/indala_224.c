#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// Indala 224-bit: PSK2 at RF/32
//   bit 0            one
//   bits 1 to 29     zero
//   bits 30 to 223   card data. Its fields aren't known
// The slot stores the whole frame.
#define INDALA_224_BITS (224)
#define INDALA_224_DATA_SIZE (INDALA_224_BITS / 8)
#define INDALA_224_PREAMBLE_BITS (30)
// Proxmark takes a frame for noise if at least 96 % of it is zeros. Such a frame has fewer ones than this.
#define INDALA_224_MIN_ONES (9)

// The preamble is the only fixed part, and there is no known checksum. A reader has to compare two frames.
static bool indala_224_valid(const uint8_t *frame) {
    // The reader calls this for every bit it receives, so look at the preamble before counting
    if (lf_bits_get(frame, 0, INDALA_224_PREAMBLE_BITS) != 1u << (INDALA_224_PREAMBLE_BITS - 1)) {
        return false;
    }
    uint8_t ones = 0;
    for (uint8_t i = 0; i < INDALA_224_BITS; i++) {
        ones += lf_bit_get(frame, i);
    }
    return ones >= INDALA_224_MIN_ONES;
}

static bool indala_224_encode(const uint8_t *data, uint8_t *frame) {
    if (!indala_224_valid(data)) {
        return false;
    }
    memcpy(frame, data, INDALA_224_DATA_SIZE);
    return true;
}

static bool indala_224_decode(const uint8_t *frame, uint8_t *data) {
    if (!indala_224_valid(frame)) {
        return false;
    }
    memcpy(data, frame, INDALA_224_DATA_SIZE);
    return true;
}

// Made up: the preamble, then the second word of a 64-bit Indala card (FC 123, card 1337) six times
static const uint8_t indala_224_factory_data[INDALA_224_DATA_SIZE] = {
    0x80, 0x00, 0x00, 0x00, 0x8F, 0x49, 0xD2, 0xA1, 0x8F, 0x49, 0xD2, 0xA1, 0x8F, 0x49,
    0xD2, 0xA1, 0x8F, 0x49, 0xD2, 0xA1, 0x8F, 0x49, 0xD2, 0xA1, 0x8F, 0x49, 0xD2, 0xA1,
};

const protocol indala_224 = {
    .tag_type = TAG_TYPE_INDALA_224,
    .data_size = INDALA_224_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_PSK,
        .coding = LF_PSK_2,
        .bit_cycles = 32,
        .sub_div_0 = 2,
        // The card data can have an odd number of ones
        .flags = LF_MODF_TWICE,
        .frame_bits = INDALA_224_BITS,
    },
    .encode = indala_224_encode,
    .decode = indala_224_decode,
    .factory_data = indala_224_factory_data,
};
