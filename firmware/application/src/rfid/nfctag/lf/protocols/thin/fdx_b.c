#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// FDX-B animal tag (ISO 11784 and 11785): ASK diphase, 32 carrier cycles per bit, 128 bits
//   bits 0 to 10    ten zeros and a one
//   bits 11 to 127  thirteen data bytes with a 1 after each. The least significant bit of a byte goes first
// The slot data is the thirteen data bytes:
//   bytes 0 to 7    identification code, least significant byte first: national code (38 bits), country code (10), data
//                   block flag, RUDI bit, start digit (3), reserved (2), user information (5), retagging counter (3),
//                   animal flag
//   bytes 8 to 9    CRC-16/KERMIT over bytes 0 to 7, least significant byte first
//   bytes 10 to 12  trailer. No checksum covers it
// PhreakByte saves the same thirteen bytes under this tag type. Keep the layout: a slot with a right CRC then works in
// both firmwares.
#define FDXB_DATA_SIZE (13)
#define FDXB_CODE_SIZE (8)
#define FDXB_HEADER_BITS (11)
#define FDXB_HEADER (0x001)
#define FDXB_GROUP_BITS (9)

// An FDX-B reader's field is at 134.2 kHz, where a bit lasts 238.5 us. The PWM runs from the Chameleon's own clock, and
// 30 cycles at 125 kHz are 240 us. A bit of 32 cycles would be 7 % too long. This is only the played length: a reader
// has to count 32 cycles of its own carrier.
#define FDXB_PLAYED_BIT_CYCLES (30)
// A T5577 takes its clock from the field, so it gets the real 32 cycles: RF/32, diphase, four data blocks
#define FDXB_T55XX_BLOCK0 (0x00098080)

static bool fdxb_crc_ok(const uint8_t *data) {
    uint16_t crc = 0;
    for (uint8_t i = 0; i < FDXB_CODE_SIZE; i++) {
        crc ^= data[i];
        for (uint8_t bit = 0; bit < 8; bit++) {
            crc = (uint16_t)((crc >> 1) ^ ((crc & 1) ? 0x8408 : 0));
        }
    }
    return data[8] == (crc & 0xFF) && data[9] == crc >> 8;
}

static bool fdxb_encode(const uint8_t *data, uint8_t *frame) {
    if (!fdxb_crc_ok(data)) {
        return false;
    }
    lf_bit_set(frame, FDXB_HEADER_BITS - 1, true);
    for (uint8_t i = 0; i < FDXB_DATA_SIZE; i++) {
        const uint8_t pos = FDXB_HEADER_BITS + i * FDXB_GROUP_BITS;
        for (uint8_t bit = 0; bit < 8; bit++) {
            lf_bit_set(frame, pos + bit, (data[i] >> bit) & 1);
        }
        lf_bit_set(frame, pos + 8, true);
    }
    return true;
}

static bool fdxb_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, FDXB_HEADER_BITS) != FDXB_HEADER) {
        return false;
    }
    uint8_t card[FDXB_DATA_SIZE] = {0};
    for (uint8_t i = 0; i < FDXB_DATA_SIZE; i++) {
        const uint8_t pos = FDXB_HEADER_BITS + i * FDXB_GROUP_BITS;
        for (uint8_t bit = 0; bit < 8; bit++) {
            card[i] |= (uint8_t)(lf_bit_get(frame, pos + bit) << bit);
        }
        if (!lf_bit_get(frame, pos + 8)) {
            return false;
        }
    }
    if (!fdxb_crc_ok(card)) {
        return false;
    }
    memcpy(data, card, FDXB_DATA_SIZE);
    return true;
}

// Country 999 (the test range), national code 1337, animal flag set
static const uint8_t fdxb_factory_data[FDXB_DATA_SIZE] = {
    0x39, 0x05, 0x00, 0x00, 0xC0, 0xF9, 0x00, 0x80, 0xD3, 0x1E, 0x00, 0x00, 0x00,
};

const protocol fdxb = {
    .tag_type = TAG_TYPE_FDXB,
    .data_size = FDXB_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_ASK,
        .coding = LF_ASK_BIPHASE,
        .bit_cycles = FDXB_PLAYED_BIT_CYCLES,
        .flags = LF_MODF_INVERT | LF_MODF_TWICE,
        .frame_bits = 128,
    },
    .encode = fdxb_encode,
    .decode = fdxb_decode,
    .factory_data = fdxb_factory_data,
    .t55xx_block0 = FDXB_T55XX_BLOCK0,
};
