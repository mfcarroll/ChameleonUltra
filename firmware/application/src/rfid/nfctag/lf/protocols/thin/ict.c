#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// ICT: FSK2a at RF/50, 224 bits, in two forms. In both, a Manchester pair 10 is a 1 and 01 is a 0.
//   24X     1111, then 94 Manchester pairs that start 01 10, then 32 zeros
//   GT 081  1111, then 76 Manchester pairs that start 01 01 01 01 01 10 01 01, then 68 zeros
// The data's fields aren't known, and neither is a checksum.
// Slot data: the whole frame.
#define ICT_DATA_SIZE (28)
#define ICT_FRAME_BITS (224)
#define ICT_24X_START (0xF6)
#define ICT_24X_PAIRS_END (192)
#define ICT_GT081_START (0xF5565)
#define ICT_GT081_PAIRS_END (156)

static bool ict_frame_valid(const uint8_t *frame) {
    uint16_t pairs_end;
    if (lf_bits_get(frame, 0, 8) == ICT_24X_START) {
        pairs_end = ICT_24X_PAIRS_END;
    } else if (lf_bits_get(frame, 0, 20) == ICT_GT081_START) {
        pairs_end = ICT_GT081_PAIRS_END;
    } else {
        return false;
    }
    for (uint16_t i = 4; i < pairs_end; i += 2) {
        if (lf_bit_get(frame, i) == lf_bit_get(frame, i + 1)) {
            return false;
        }
    }
    for (uint16_t i = pairs_end; i < ICT_FRAME_BITS; i++) {
        if (lf_bit_get(frame, i)) {
            return false;
        }
    }
    return true;
}

static bool ict_encode(const uint8_t *data, uint8_t *frame) {
    if (!ict_frame_valid(data)) {
        return false;
    }
    memcpy(frame, data, ICT_DATA_SIZE);
    return true;
}

static bool ict_decode(const uint8_t *frame, uint8_t *data) {
    if (!ict_frame_valid(frame)) {
        return false;
    }
    memcpy(data, frame, ICT_DATA_SIZE);
    return true;
}

// A made-up 24X frame
static const uint8_t ict_factory_data[ICT_DATA_SIZE] = {
    0xF6, 0x9A, 0xA9, 0x9A, 0x6A, 0x99, 0x96, 0xA5, 0x59, 0x55, 0x9A, 0x69, 0x65, 0x5A,
    0x6A, 0x95, 0x65, 0xA5, 0xA6, 0x96, 0xA5, 0xA5, 0x6A, 0x96, 0x00, 0x00, 0x00, 0x00,
};

const protocol ict = {
    .tag_type = TAG_TYPE_ICT,
    .data_size = ICT_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_FSK,
        .bit_cycles = 50,
        .sub_div_0 = 8,
        .sub_div_1 = 10,
        .frame_bits = ICT_FRAME_BITS,
    },
    .encode = ict_encode,
    .decode = ict_decode,
    .factory_data = ict_factory_data,
};
