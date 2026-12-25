#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// Keri NXT: FSK2a at RF/50, 128 bits
//   bits 0 to 31    preamble 0x00010101
//   bits 32 to 127  the card's data. Its fields aren't known, and neither is a checksum
// Slot data: bits 32 to 127.
#define KERI_NXT_DATA_SIZE (12)
#define KERI_NXT_PREAMBLE (0x00010101)
#define KERI_NXT_FRAME_BYTES (16)

// A Farpointe Pyramid frame can start with the same 32 bits. It has odd parity in every byte after the first, and a
// CRC-8/MAXIM of bytes 2 to 14 in byte 15, which has no parity.
static bool keri_nxt_is_pyramid(const uint8_t *frame) {
    uint8_t crc = 0;
    for (uint8_t i = 1; i < KERI_NXT_FRAME_BYTES - 1; i++) {
        uint8_t ones = 0;
        for (uint8_t bit = 0; bit < 8; bit++) {
            ones += (frame[i] >> bit) & 1;
        }
        if (ones % 2 == 0) {
            return false;
        }
        if (i == 1) {
            continue;
        }
        crc ^= frame[i];
        for (uint8_t bit = 0; bit < 8; bit++) {
            crc = (crc & 1) ? (uint8_t)((crc >> 1) ^ 0x8C) : (uint8_t)(crc >> 1);
        }
    }
    return crc == frame[KERI_NXT_FRAME_BYTES - 1];
}

static bool keri_nxt_frame_valid(const uint8_t *frame) {
    static const uint8_t zeros[KERI_NXT_DATA_SIZE] = {0};
    return lf_bits_get(frame, 0, 32) == KERI_NXT_PREAMBLE && memcmp(frame + 4, zeros, sizeof(zeros)) != 0 &&
           !keri_nxt_is_pyramid(frame);
}

static bool keri_nxt_encode(const uint8_t *data, uint8_t *frame) {
    lf_bits_set(frame, 0, 32, KERI_NXT_PREAMBLE);
    memcpy(frame + 4, data, KERI_NXT_DATA_SIZE);
    return keri_nxt_frame_valid(frame);
}

static bool keri_nxt_decode(const uint8_t *frame, uint8_t *data) {
    if (!keri_nxt_frame_valid(frame)) {
        return false;
    }
    memcpy(data, frame + 4, KERI_NXT_DATA_SIZE);
    return true;
}

// Made up
static const uint8_t keri_nxt_factory_data[KERI_NXT_DATA_SIZE] = {
    0x01, 0x01, 0x01, 0x01, 0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC, 0xDE, 0xF0,
};

const protocol keri_nxt = {
    .tag_type = TAG_TYPE_KERI_NXT,
    .data_size = KERI_NXT_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_FSK,
        .bit_cycles = 50,
        .sub_div_0 = 8,
        .sub_div_1 = 10,
        .frame_bits = 128,
    },
    .encode = keri_nxt_encode,
    .decode = keri_nxt_decode,
    .three_frames = true,
    .factory_data = keri_nxt_factory_data,
};
