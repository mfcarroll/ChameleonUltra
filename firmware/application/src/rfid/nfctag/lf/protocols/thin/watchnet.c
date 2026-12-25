#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// WatchNET: FSK2a at RF/50, 96 bits
//   bits 0 to 11   preamble 0x1FE
//   bits 12 to 95  21 groups of 3 data bits, each followed by its odd parity bit
// The 63 data bits are the card format's length in bits (8 bits) and the card's Wiegand bits. The known format has 55:
// even parity, 21 bits of facility code, 32 bits of card number, odd parity.
// Slot data: the 63 data bits from the most significant bit of data[0] on, then a zero bit.
#define WATCHNET_DATA_SIZE (8)
#define WATCHNET_PREAMBLE (0x1FE)
#define WATCHNET_GROUPS (21)
// An inverted AWID frame can have a valid preamble and valid parity here too. Only this length check refuses it.
#define WATCHNET_LENGTH_MIN (26)
#define WATCHNET_LENGTH_MAX (WATCHNET_GROUPS * 3 - 8)

static uint8_t watchnet_group(uint8_t bits) {
    const uint8_t parity = (~(bits ^ (bits >> 1) ^ (bits >> 2))) & 1;
    return (uint8_t)((bits << 1) | parity);
}

static bool watchnet_data_valid(const uint8_t *data) {
    return data[0] >= WATCHNET_LENGTH_MIN && data[0] <= WATCHNET_LENGTH_MAX &&
           (data[WATCHNET_DATA_SIZE - 1] & 0x01) == 0;
}

static bool watchnet_encode(const uint8_t *data, uint8_t *frame) {
    if (!watchnet_data_valid(data)) {
        return false;
    }
    lf_bits_set(frame, 0, 12, WATCHNET_PREAMBLE);
    for (uint8_t i = 0; i < WATCHNET_GROUPS; i++) {
        lf_bits_set(frame, 12 + i * 4, 4, watchnet_group((uint8_t)lf_bits_get(data, i * 3, 3)));
    }
    return true;
}

static bool watchnet_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 12) != WATCHNET_PREAMBLE) {
        return false;
    }
    uint8_t card[WATCHNET_DATA_SIZE] = {0};
    for (uint8_t i = 0; i < WATCHNET_GROUPS; i++) {
        const uint8_t group = (uint8_t)lf_bits_get(frame, 12 + i * 4, 4);
        if (group != watchnet_group(group >> 1)) {
            return false;
        }
        lf_bits_set(card, i * 3, 3, group >> 1);
    }
    if (!watchnet_data_valid(card)) {
        return false;
    }
    memcpy(data, card, sizeof(card));
    return true;
}

// FC 100, card 1234
static const uint8_t watchnet_factory_data[WATCHNET_DATA_SIZE] = {0x37, 0x80, 0x01, 0x90, 0x00, 0x00, 0x13, 0x48};

const protocol watchnet = {
    .tag_type = TAG_TYPE_WATCHNET,
    .data_size = WATCHNET_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_FSK,
        .bit_cycles = 50,
        .sub_div_0 = 8,
        .sub_div_1 = 10,
        .frame_bits = 96,
    },
    .encode = watchnet_encode,
    .decode = watchnet_decode,
    .factory_data = watchnet_factory_data,
};
