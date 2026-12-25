#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// Visa2000: ASK Manchester at RF/64, 96 bits, with the T5577 sequence terminator in front
//   bits 0 to 31   "VIS2" in ASCII
//   bits 32 to 63  card number
//   bits 64 to 83  zero
//   bits 84 to 91  a parity bit for each 4-bit digit of the card number, in the same order. 1 if the digit has an odd
//                  number of ones
//   bits 92 to 95  XOR of the card number's digits
#define VISA2000_DATA_SIZE (4)
#define VISA2000_PREAMBLE (0x56495332)
#define VISA2000_DIGITS (8)

// Bits 64 to 95 for a card number
static uint32_t visa2000_check(uint32_t card) {
    uint32_t parity = 0;
    uint32_t sum = 0;
    for (uint8_t i = 0; i < VISA2000_DIGITS; i++) {
        const uint32_t digit = (card >> (4 * i)) & 0x0F;
        parity |= ((digit ^ (digit >> 1) ^ (digit >> 2) ^ (digit >> 3)) & 1) << i;
        sum ^= digit;
    }
    return parity << 4 | sum;
}

static bool visa2000_encode(const uint8_t *data, uint8_t *frame) {
    lf_bits_set(frame, 0, 32, VISA2000_PREAMBLE);
    memcpy(frame + 4, data, VISA2000_DATA_SIZE);
    lf_bits_set(frame, 64, 32, visa2000_check(lf_bits_get(data, 0, 32)));
    return true;
}

static bool visa2000_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 32) != VISA2000_PREAMBLE ||
            lf_bits_get(frame, 64, 32) != visa2000_check(lf_bits_get(frame, 32, 32))) {
        return false;
    }
    memcpy(data, frame + 4, VISA2000_DATA_SIZE);
    return true;
}

// Card 1337
static const uint8_t visa2000_factory_data[VISA2000_DATA_SIZE] = {0x00, 0x00, 0x05, 0x39};

const protocol visa2000 = {
    .tag_type = TAG_TYPE_VISA2000,
    .data_size = VISA2000_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_ASK,
        .coding = LF_ASK_MANCHESTER,
        .bit_cycles = 64,
        .flags = LF_MODF_TERMINATOR,
        .frame_bits = 96,
    },
    .encode = visa2000_encode,
    .decode = visa2000_decode,
    .factory_data = visa2000_factory_data,
};
