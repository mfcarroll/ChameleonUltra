#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// The general raw type: the slot stores the air format and the frame, so it can play any card the modulators can.
//   byte 0         record version
//   bytes 1 to 3   zero
//   bytes 4 to 11  lf_modulation_t, with frame_bits in little-endian order
//   bytes 12 to 39 the frame, most significant bit first, then zeros
// A record with a value that has no meaning isn't valid. A later firmware can then give it one, without a change to how
// the saved cards play.
#define LF_RAW_VERSION (1)
#define LF_RAW_MOD (4)
#define LF_RAW_FRAME (12)
#define LF_RAW_DATA_SIZE (LF_RAW_FRAME + LF_FRAME_MAX_BYTES)

_Static_assert(LF_RAW_DATA_SIZE <= LF_PROTOCOL_DATA_MAX, "the LF slot buffer is too small for the raw type");

static bool only_known_values(const lf_modulation_t *m) {
    const uint8_t flags = LF_MODF_INVERT | LF_MODF_TWICE | LF_MODF_CARRIER_134;
    switch (m->modulation) {
        case LF_MODULATION_ASK:
            return !(m->flags & ~(flags | LF_MODF_TERMINATOR)) && m->sub_div_0 == 0 &&
                   m->sub_div_1 == 0;
        case LF_MODULATION_FSK:
            return !(m->flags & ~(flags | LF_MODF_TERMINATOR | LF_MODF_FSK_EDGE_SET(0x03))) && m->coding == 0 &&
                   LF_MODF_FSK_EDGE(m->flags) != LF_FSK_WHOLE_FRAME;  // the client doesn't know this rule
        case LF_MODULATION_PSK:
            return !(m->flags & ~flags) && m->sub_div_1 == 0;
        default:
            return false;
    }
}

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
    for (uint16_t i = mod->frame_bits; i < LF_FRAME_MAX_BITS; i++) {
        if (lf_bit_get(data + LF_RAW_FRAME, i)) {
            return false;
        }
    }
    return only_known_values(mod);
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
