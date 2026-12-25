#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// FDX-A (FECAVA, Destron): FSK2 at RF/50, 96 bits
//   bits 0 to 15   preamble 0xAAE2
//   bits 16 to 95  five bytes, two frame bits to a bit: 01 for a 1, 10 for a 0
// Each byte is an odd parity bit and 7 bits of the ID.
// Slot data: the ID as Proxmark3 prints it, five bytes with a zero top bit.
#define FDXA_DATA_SIZE (5)
#define FDXA_PREAMBLE (0xAAE2)
#define FDXA_BITS (FDXA_DATA_SIZE * 8)

static uint8_t fdxa_with_parity(uint8_t id) {
    uint8_t parity = 1;
    for (uint8_t i = 0; i < 7; i++) {
        parity ^= (id >> i) & 1;
    }
    return (uint8_t)((parity << 7) | id);
}

static bool fdxa_encode(const uint8_t *data, uint8_t *frame) {
    uint8_t id[FDXA_DATA_SIZE];
    for (uint8_t i = 0; i < FDXA_DATA_SIZE; i++) {
        if (data[i] & 0x80) {
            return false;
        }
        id[i] = fdxa_with_parity(data[i]);
    }
    lf_bits_set(frame, 0, 16, FDXA_PREAMBLE);
    for (uint8_t i = 0; i < FDXA_BITS; i++) {
        lf_bits_set(frame, 16 + i * 2, 2, lf_bit_get(id, i) ? 1 : 2);
    }
    return true;
}

static bool fdxa_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 16) != FDXA_PREAMBLE) {
        return false;
    }
    uint8_t id[FDXA_DATA_SIZE] = {0};
    for (uint8_t i = 0; i < FDXA_BITS; i++) {
        const uint8_t pair = (uint8_t)lf_bits_get(frame, 16 + i * 2, 2);
        if (pair != 1 && pair != 2) {
            return false;
        }
        lf_bit_set(id, i, pair == 1);
    }
    for (uint8_t i = 0; i < FDXA_DATA_SIZE; i++) {
        const uint8_t bits = id[i] & 0x7F;
        if (id[i] != fdxa_with_parity(bits)) {
            return false;
        }
        id[i] = bits;
    }
    memcpy(data, id, sizeof(id));
    return true;
}

static const uint8_t fdxa_factory_data[FDXA_DATA_SIZE] = {0x1A, 0x2B, 0x3C, 0x4D, 0x5E};

const protocol fdxa = {
    .tag_type = TAG_TYPE_FDXA,
    .data_size = FDXA_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_FSK,
        .bit_cycles = 50,
        .sub_div_0 = 10,
        .sub_div_1 = 8,
        .frame_bits = 96,
    },
    .encode = fdxa_encode,
    .decode = fdxa_decode,
    .factory_data = fdxa_factory_data,
};
