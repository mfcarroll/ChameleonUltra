#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// AWID: FSK2a at RF/50, 96 bits
//   bits 0 to 7   preamble 0x01
//   bits 8 to 95  22 groups of 3 data bits, each followed by its odd parity bit
// The 66 data bits are the card format's length in bits (8 bits), the card's Wiegand bits, and padding.
// Slot data: the 66 data bits from the most significant bit of data[0] on, then 6 zero bits.
#define AWID_DATA_SIZE (9)
#define AWID_PREAMBLE (0x01)
#define AWID_GROUPS (22)
// An inverted WatchNET frame has a valid preamble and valid parity here too. Only this length check refuses it.
#define AWID_LENGTH_MIN (26)
#define AWID_LENGTH_MAX (AWID_GROUPS * 3 - 8)

static uint8_t awid_group(uint8_t bits) {
    const uint8_t parity = (~(bits ^ (bits >> 1) ^ (bits >> 2))) & 1;
    return (uint8_t)((bits << 1) | parity);
}

static bool awid_data_valid(const uint8_t *data) {
    return data[0] >= AWID_LENGTH_MIN && data[0] <= AWID_LENGTH_MAX && (data[AWID_DATA_SIZE - 1] & 0x3F) == 0;
}

static bool awid_encode(const uint8_t *data, uint8_t *frame) {
    if (!awid_data_valid(data)) {
        return false;
    }
    lf_bits_set(frame, 0, 8, AWID_PREAMBLE);
    for (uint8_t i = 0; i < AWID_GROUPS; i++) {
        lf_bits_set(frame, 8 + i * 4, 4, awid_group((uint8_t)lf_bits_get(data, i * 3, 3)));
    }
    return true;
}

static bool awid_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 8) != AWID_PREAMBLE) {
        return false;
    }
    uint8_t card[AWID_DATA_SIZE] = {0};
    for (uint8_t i = 0; i < AWID_GROUPS; i++) {
        const uint8_t group = (uint8_t)lf_bits_get(frame, 8 + i * 4, 4);
        if (group != awid_group(group >> 1)) {
            return false;
        }
        lf_bits_set(card, i * 3, 3, group >> 1);
    }
    if (!awid_data_valid(card)) {
        return false;
    }
    memcpy(data, card, sizeof(card));
    return true;
}

// 26-bit, FC 123, card 1337
static const uint8_t awid_factory_data[AWID_DATA_SIZE] = {0x1A, 0x3D, 0x82, 0x9C, 0xC0, 0x00, 0x00, 0x00, 0x00};

const protocol awid = {
    .tag_type = TAG_TYPE_AWID,
    .data_size = AWID_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_FSK,
        .bit_cycles = 50,
        .sub_div_0 = 8,
        .sub_div_1 = 10,
        .frame_bits = 96,
    },
    .encode = awid_encode,
    .decode = awid_decode,
    .factory_data = awid_factory_data,
};
