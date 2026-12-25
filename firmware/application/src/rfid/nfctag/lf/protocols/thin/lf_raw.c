#include <string.h>

#include "protocols/protocols.h"

// The general raw type: the slot stores the air format and the frame, so it can play any card the modulators can.
//   byte 0         record version
//   bytes 1 to 3   zero
//   bytes 4 to 11  lf_modulation_t, with frame_bits in little-endian order
//   bytes 12 to 39 the frame, most significant bit first. Bytes past the frame's end are zero
#define LF_RAW_VERSION (1)
#define LF_RAW_MOD (4)
#define LF_RAW_FRAME (12)
#define LF_RAW_DATA_SIZE (LF_RAW_FRAME + LF_FRAME_MAX_BYTES)

_Static_assert(LF_RAW_DATA_SIZE <= LF_PROTOCOL_DATA_MAX, "the LF slot buffer is too small for the raw type");

static bool lf_raw_describe(const uint8_t *data, lf_modulation_t *mod) {
    if (data[0] != LF_RAW_VERSION || data[1] != 0 || data[2] != 0 || data[3] != 0) {
        return false;
    }
    const uint8_t *m = data + LF_RAW_MOD;
    *mod = (lf_modulation_t) {
        .modulation = m[0],
        .coding = m[1],
        .bit_cycles = m[2],
        .sub_div_0 = m[3],
        .sub_div_1 = m[4],
        .flags = m[5],
        .frame_bits = (uint16_t)(m[6] | m[7] << 8),
    };
    return true;
}

static bool lf_raw_encode(const uint8_t *data, uint8_t *frame) {
    memcpy(frame, data + LF_RAW_FRAME, LF_FRAME_MAX_BYTES);
    return true;
}

// The frame that a new EM410x slot sends
static const uint8_t lf_raw_factory_data[LF_RAW_DATA_SIZE] = {
    LF_RAW_VERSION, 0, 0, 0,
    LF_MODULATION_ASK, LF_ASK_MANCHESTER, 64, 0, 0, 0, 64, 0,
    0xFF, 0xEF, 0xB4, 0xDD, 0xFB, 0xDF, 0x46, 0x20,
};

const protocol lf_raw = {
    .tag_type = TAG_TYPE_LF_RAW,
    .data_size = LF_RAW_DATA_SIZE,
    .encode = lf_raw_encode,
    .describe = lf_raw_describe,
    .factory_data = lf_raw_factory_data,
};
