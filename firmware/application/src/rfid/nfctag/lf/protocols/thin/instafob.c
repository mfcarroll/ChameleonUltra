#include <string.h>

#include "protocols/protocols.h"

// InstaFob, by Hillman: ASK Manchester at RF/32, 224 bits, with the T5577 sequence terminator in front. The Flipper
// decodes a frame only when a terminator follows it.
//   bits 0 to 31    0x00107060
//   bits 32 to 63   card data
//   bits 64 to 223  zero in the fobs a Flipper writes. decode() refuses a fob with anything else here, because the slot
//                   doesn't keep these bits
#define INSTAFOB_DATA_SIZE (4)
#define INSTAFOB_FRAME_SIZE (28)

static const uint8_t instafob_preamble[4] = {0x00, 0x10, 0x70, 0x60};

static bool instafob_encode(const uint8_t *data, uint8_t *frame) {
    memcpy(frame, instafob_preamble, sizeof(instafob_preamble));
    memcpy(frame + sizeof(instafob_preamble), data, INSTAFOB_DATA_SIZE);
    return true;
}

static bool instafob_decode(const uint8_t *frame, uint8_t *data) {
    if (memcmp(frame, instafob_preamble, sizeof(instafob_preamble)) != 0) {
        return false;
    }
    for (uint8_t i = sizeof(instafob_preamble) + INSTAFOB_DATA_SIZE; i < INSTAFOB_FRAME_SIZE; i++) {
        if (frame[i] != 0) {
            return false;
        }
    }
    memcpy(data, frame + sizeof(instafob_preamble), INSTAFOB_DATA_SIZE);
    return true;
}

static const uint8_t instafob_factory_data[INSTAFOB_DATA_SIZE] = {0x00, 0x00, 0x05, 0x39};

const protocol instafob = {
    .tag_type = TAG_TYPE_INSTAFOB,
    .data_size = INSTAFOB_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_ASK,
        .coding = LF_ASK_MANCHESTER,
        .bit_cycles = 32,
        .flags = LF_MODF_TERMINATOR,
        .frame_bits = INSTAFOB_FRAME_SIZE * 8,
    },
    .encode = instafob_encode,
    .decode = instafob_decode,
    .three_frames = true,
    .factory_data = instafob_factory_data,
};
