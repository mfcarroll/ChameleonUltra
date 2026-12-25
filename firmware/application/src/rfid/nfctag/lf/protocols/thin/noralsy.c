#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// Noralsy: ASK Manchester at RF/32, 96 bits, with the T5577 sequence terminator in front. The fields are 4-bit digits.
//   bits 0 to 11   preamble 0xBB0
//   bits 12 to 31  0x214FF or 0x314FF on the cards seen so far. The meaning isn't known
//   bits 32 to 43  the first three digits of the card number, in BCD
//   bits 44 to 51  the last two digits of the year, in BCD
//   bits 52 to 55  zero on the cards seen so far
//   bits 56 to 71  the last four digits of the card number, in BCD
//   bits 72 to 75  XOR of the digits in bits 32 to 71
//   bits 76 to 79  XOR of the digits in bits 0 to 75
//   bits 80 to 95  zero on the cards seen so far. decode() refuses a card with anything else here, because the slot
//                  doesn't keep these bits
// The slot holds bits 0 to 71. That includes the two fields with an unknown meaning.
#define NORALSY_DATA_SIZE (9)
#define NORALSY_PREAMBLE (0xBB0)

static uint8_t noralsy_xor(const uint8_t *frame, uint8_t start, uint8_t end) {
    uint8_t sum = 0;
    for (uint8_t i = start; i < end; i += 4) {
        sum ^= (uint8_t)lf_bits_get(frame, i, 4);
    }
    return sum;
}

static bool noralsy_encode(const uint8_t *data, uint8_t *frame) {
    memcpy(frame, data, NORALSY_DATA_SIZE);
    lf_bits_set(frame, 72, 4, noralsy_xor(frame, 32, 72));
    lf_bits_set(frame, 76, 4, noralsy_xor(frame, 0, 76));
    return lf_bits_get(frame, 0, 12) == NORALSY_PREAMBLE;
}

static bool noralsy_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 12) != NORALSY_PREAMBLE || lf_bits_get(frame, 80, 16) != 0 ||
            lf_bits_get(frame, 72, 4) != noralsy_xor(frame, 32, 72) ||
            lf_bits_get(frame, 76, 4) != noralsy_xor(frame, 0, 76)) {
        return false;
    }
    memcpy(data, frame, NORALSY_DATA_SIZE);
    return true;
}

// Card 1337, year 2024
static const uint8_t noralsy_factory_data[NORALSY_DATA_SIZE] = {0xBB, 0x02, 0x14, 0xFF, 0x00, 0x02, 0x40, 0x13, 0x37};

const protocol noralsy = {
    .tag_type = TAG_TYPE_NORALSY,
    .data_size = NORALSY_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_ASK,
        .coding = LF_ASK_MANCHESTER,
        .bit_cycles = 32,
        .flags = LF_MODF_TERMINATOR,
        .frame_bits = 96,
    },
    .encode = noralsy_encode,
    .decode = noralsy_decode,
    .factory_data = noralsy_factory_data,
};
