#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// NexWatch, also sold as Nexkey, Quadrakey and Honeywell: PSK1 at RF/32, 96 bits
//   bits 0 to 7    preamble 0x56
//   bits 8 to 39   zero
//   bits 40 to 71  card number, with its bits scrambled
//   bits 72 to 75  mode
//   bits 76 to 79  parity over the card number and the mode
//   bits 80 to 87  checksum. It depends on the brand
//   bits 88 to 95  zero on the cards Proxmark makes. Not checked here. Proxmark finds a card only if the last four bits
//                  are zero
// The slot stores bits 40 to 95 as they are. The client does the scramble and the checksum.
#define NEXWATCH_DATA_SIZE (7)
#define NEXWATCH_PREAMBLE (0x56)
#define NEXWATCH_DATA_POS (40)

// Each parity bit covers one bit of every nibble. In the parity nibble, the first and last bits are swapped.
static bool nexwatch_parity_ok(const uint8_t *data) {
    uint8_t parity = data[4] >> 4;
    for (uint8_t i = 0; i < 4; i++) {
        parity ^= (data[i] >> 4) ^ (data[i] & 0x0F);
    }
    parity = (uint8_t)((parity & 0x06) | (parity >> 3) | ((parity & 0x01) << 3));
    return parity == (data[4] & 0x0F);
}

static bool nexwatch_encode(const uint8_t *data, uint8_t *frame) {
    if (!nexwatch_parity_ok(data)) {
        return false;
    }
    lf_bits_set(frame, 0, 8, NEXWATCH_PREAMBLE);
    for (uint8_t i = 0; i < NEXWATCH_DATA_SIZE; i++) {
        lf_bits_set(frame, NEXWATCH_DATA_POS + i * 8, 8, data[i]);
    }
    return true;
}

// The checksum isn't checked, because every value is right for some brand byte
static bool nexwatch_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 8) != NEXWATCH_PREAMBLE || lf_bits_get(frame, 8, 32) != 0) {
        return false;
    }
    uint8_t card[NEXWATCH_DATA_SIZE];
    for (uint8_t i = 0; i < NEXWATCH_DATA_SIZE; i++) {
        card[i] = (uint8_t)lf_bits_get(frame, NEXWATCH_DATA_POS + i * 8, 8);
    }
    if (!nexwatch_parity_ok(card)) {
        return false;
    }
    for (uint8_t i = 0; i < NEXWATCH_DATA_SIZE; i++) {
        data[i] = card[i];
    }
    return true;
}

// Nexkey card 12345678, mode 1
static const uint8_t nexwatch_factory_data[NEXWATCH_DATA_SIZE] = {0x43, 0x64, 0x55, 0x12, 0x1E, 0x60, 0x00};

const protocol nexwatch = {
    .tag_type = TAG_TYPE_NEXWATCH,
    .data_size = NEXWATCH_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_PSK,
        .coding = LF_PSK_1,
        .bit_cycles = 32,
        .sub_div_0 = 2,
        .frame_bits = 96,
    },
    .encode = nexwatch_encode,
    .decode = nexwatch_decode,
    .factory_data = nexwatch_factory_data,
};
