#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// Gallagher, formerly Cardax: ASK Manchester at RF/32, 96 bits
//   bits 0 to 15   preamble 0x7FEA
//   bits 16 to 87  eight data bytes, each followed by the inverse of its last bit
//   bits 88 to 95  CRC-8 of the eight bytes, polynomial 0x07, initial value 0x2C
// The slot holds the eight bytes as the card sends them. The card scrambles them with a substitution table. The client
// has that table and turns the bytes into the region, facility, card number and issue level.
#define GALLAGHER_DATA_SIZE (8)
#define GALLAGHER_PREAMBLE (0x7FEA)
#define GALLAGHER_DATA_BIT(i) (16 + (i) * 9)
#define GALLAGHER_CRC_BIT (88)

static uint8_t gallagher_crc(const uint8_t *data) {
    uint8_t crc = 0x2C;
    for (uint8_t i = 0; i < GALLAGHER_DATA_SIZE; i++) {
        crc ^= data[i];
        for (uint8_t bit = 0; bit < 8; bit++) {
            crc = (uint8_t)((crc << 1) ^ ((crc & 0x80) ? 0x07 : 0));
        }
    }
    return crc;
}

static bool gallagher_encode(const uint8_t *data, uint8_t *frame) {
    lf_bits_set(frame, 0, 16, GALLAGHER_PREAMBLE);
    for (uint8_t i = 0; i < GALLAGHER_DATA_SIZE; i++) {
        lf_bits_set(frame, GALLAGHER_DATA_BIT(i), 8, data[i]);
        lf_bit_set(frame, GALLAGHER_DATA_BIT(i) + 8, !(data[i] & 1));
    }
    lf_bits_set(frame, GALLAGHER_CRC_BIT, 8, gallagher_crc(data));
    return true;
}

static bool gallagher_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 16) != GALLAGHER_PREAMBLE) {
        return false;
    }
    uint8_t bytes[GALLAGHER_DATA_SIZE];
    for (uint8_t i = 0; i < GALLAGHER_DATA_SIZE; i++) {
        bytes[i] = (uint8_t)lf_bits_get(frame, GALLAGHER_DATA_BIT(i), 8);
        if (lf_bit_get(frame, GALLAGHER_DATA_BIT(i) + 8) == (bytes[i] & 1)) {
            return false;
        }
    }
    if (lf_bits_get(frame, GALLAGHER_CRC_BIT, 8) != gallagher_crc(bytes)) {
        return false;
    }
    for (uint8_t i = 0; i < GALLAGHER_DATA_SIZE; i++) {
        data[i] = bytes[i];
    }
    return true;
}

// Region 1, facility 123, card 1337, issue level 0
static const uint8_t gallagher_factory_data[GALLAGHER_DATA_SIZE] = {0xA3, 0x6C, 0x83, 0x84, 0xA3, 0xA3, 0xA3, 0x06};

const protocol gallagher = {
    .tag_type = TAG_TYPE_GALLAGHER,
    .data_size = GALLAGHER_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_ASK,
        .coding = LF_ASK_MANCHESTER,
        .bit_cycles = 32,
        .frame_bits = 96,
    },
    .encode = gallagher_encode,
    .decode = gallagher_decode,
    .factory_data = gallagher_factory_data,
};
