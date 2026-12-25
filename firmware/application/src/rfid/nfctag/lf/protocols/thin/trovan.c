#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// Trovan animal ID: PSK2 at RF/16, 64 bits
//   bits 0 to 7    sync, 01111111
//   bits 8 to 59   13 rows of 3 ID bits and a parity bit. The ID has 39 bits, most significant first
//   bits 60 to 62  parity of each of the 3 ID columns
//   bit 63         parity of bits 60 to 62
// Every parity is odd. The frame holds all of these bits inverted, as Proxmark writes them to a T5577. PSK2 flips the
// phase on a 1, which here is a 0 of the table above.
#define TROVAN_DATA_SIZE (5)
#define TROVAN_SYNC_BITS (8)
#define TROVAN_SYNC_INVERTED (0x80)
#define TROVAN_ID_ROWS (13)

// The parity bit that gives a row of 3 bits an odd number of ones
static uint8_t trovan_row_parity(uint8_t row) {
    return (1 ^ row ^ (row >> 1) ^ (row >> 2)) & 1;
}

// data: the 39-bit ID, right-aligned in 5 bytes
static bool trovan_encode(const uint8_t *data, uint8_t *frame) {
    if (lf_bit_get(data, 0)) {
        return false;
    }
    uint8_t columns = 0x7;
    lf_bits_set(frame, 0, TROVAN_SYNC_BITS, TROVAN_SYNC_INVERTED);
    for (uint8_t i = 0; i <= TROVAN_ID_ROWS; i++) {
        const uint8_t row = i < TROVAN_ID_ROWS ? (uint8_t)lf_bits_get(data, 1 + i * 3, 3) : columns;
        columns ^= row;
        lf_bits_set(frame, TROVAN_SYNC_BITS + i * 4, 4, ~(uint32_t)(row << 1 | trovan_row_parity(row)));
    }
    return true;
}

static bool trovan_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, TROVAN_SYNC_BITS) != TROVAN_SYNC_INVERTED) {
        return false;
    }
    uint8_t id[TROVAN_DATA_SIZE] = {0};
    uint8_t columns = 0;
    for (uint8_t i = 0; i <= TROVAN_ID_ROWS; i++) {
        const uint8_t bits = ~lf_bits_get(frame, TROVAN_SYNC_BITS + i * 4, 4) & 0xF;
        const uint8_t row = bits >> 1;
        if ((bits & 1) != trovan_row_parity(row)) {
            return false;
        }
        columns ^= row;
        if (i < TROVAN_ID_ROWS) {
            lf_bits_set(id, 1 + i * 3, 3, row);
        }
    }
    if (columns != 0x7) {
        return false;
    }
    for (uint8_t i = 0; i < TROVAN_DATA_SIZE; i++) {
        data[i] = id[i];
    }
    return true;
}

// Made up
static const uint8_t trovan_factory_data[TROVAN_DATA_SIZE] = {0x00, 0x12, 0x34, 0x56, 0x78};

const protocol trovan = {
    .tag_type = TAG_TYPE_TROVAN,
    .data_size = TROVAN_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_PSK,
        .coding = LF_PSK_2,
        .bit_cycles = 16,
        .sub_div_0 = 2,
        // Every frame has an odd number of ones
        .flags = LF_MODF_TWICE,
        .frame_bits = 64,
    },
    .encode = trovan_encode,
    .decode = trovan_decode,
    .factory_data = trovan_factory_data,
    // Proxmark's block 0. It also sets the master key to 6, which turns the T5577's test mode off
    .t55xx_block0 = 0x60042040,
};
