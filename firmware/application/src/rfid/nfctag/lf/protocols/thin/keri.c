#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// Keri, MS and Internal ID cards: PSK1 at RF/32, 64 bits
//   bits 0 to 28   zero
//   bits 29 to 60  internal ID, 32 bits. Its first bit is always 1
//   bits 61 to 63  one
// The slot stores the internal ID, most significant byte first. An MS card's facility code and card number are
// scrambled into the internal ID, and the client does that conversion.
#define KERI_DATA_SIZE (4)
#define KERI_ID_POS (29)
#define KERI_TRAILER_POS (61)

static bool keri_encode(const uint8_t *data, uint8_t *frame) {
    if (!lf_bit_get(data, 0)) {
        return false;
    }
    lf_bits_set(frame, KERI_ID_POS, 32, lf_bits_get(data, 0, 32));
    lf_bits_set(frame, KERI_TRAILER_POS, 3, 0x7);
    return true;
}

// The frame has no checksum, so a wrong bit in the ID gives a wrong ID. A reader has to compare two frames.
static bool keri_decode(const uint8_t *frame, uint8_t *data) {
    // The 29 zeros and the ID's first bit
    if (lf_bits_get(frame, 0, KERI_ID_POS + 1) != 1 || lf_bits_get(frame, KERI_TRAILER_POS, 3) != 0x7) {
        return false;
    }
    lf_bits_set(data, 0, 32, lf_bits_get(frame, KERI_ID_POS, 32));
    return true;
}

// Internal ID 12345
static const uint8_t keri_factory_data[KERI_DATA_SIZE] = {0x80, 0x00, 0x30, 0x39};

const protocol keri = {
    .tag_type = TAG_TYPE_KERI,
    .data_size = KERI_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_PSK,
        .coding = LF_PSK_1,
        .bit_cycles = 32,
        .sub_div_0 = 2,
        .frame_bits = 64,
    },
    .encode = keri_encode,
    .decode = keri_decode,
    .factory_data = keri_factory_data,
    // Proxmark's block 0. It gives RF/32 through the T5577's extended mode
    .t55xx_block0 = 0x603E1040,
};
