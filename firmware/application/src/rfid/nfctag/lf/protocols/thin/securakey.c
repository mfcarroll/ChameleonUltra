#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// Securakey: ASK Manchester at RF/40, in two lengths. Both start with 0, nine ones and 0. Data bytes follow from bit
// 11, with a zero after each byte.
//   96 bits: nine bytes, then four zeros. Byte 0 is 0x40 plus the length of the Wiegand number. The number ends with
//            byte 5. Bytes 6 and 7 look like a checksum. Proxmark3 doesn't know its formula.
//   64 bits, "Securakey Short": six bytes, without a zero after the last one. Byte 0 is 0. The card number ends with
//            byte 5.
// The slot holds the nine bytes, with the unknown checksum. Bytes 6 to 8 of a short card are 0.
#define SECURAKEY_DATA_SIZE (9)
#define SECURAKEY_SHORT_SIZE (6)
#define SECURAKEY_FRAME_BITS (96)
#define SECURAKEY_SHORT_FRAME_BITS (64)
#define SECURAKEY_START (0x3FE)  // the first 11 bits
#define SECURAKEY_BYTE_BIT(i) (11 + (i) * 9)
#define SECURAKEY_LENGTH_FLAG (0x40)
#define SECURAKEY_LENGTH_MIN (18)
#define SECURAKEY_LENGTH_MAX (40)
#define SECURAKEY_NUMBER_END (48)  // the bit of the nine bytes after the Wiegand number

static bool securakey_is_short(const uint8_t *data) {
    return data[0] == 0;
}

static bool securakey_valid(const uint8_t *data) {
    if (securakey_is_short(data)) {
        // Proxmark3 takes a card as short only if its first 32 bits are 0x7FC00000
        return data[1] == 0 && (data[2] & 0xE0) == 0 && data[6] == 0 && data[7] == 0 && data[8] == 0;
    }
    const uint8_t length = data[0] ^ SECURAKEY_LENGTH_FLAG;
    return length >= SECURAKEY_LENGTH_MIN && length <= SECURAKEY_LENGTH_MAX;
}

static bool securakey_odd(const uint8_t *data, uint8_t start, uint8_t count) {
    bool odd = false;
    for (uint8_t i = 0; i < count; i++) {
        odd ^= lf_bit_get(data, start + i);
    }
    return odd;
}

// The first half of the Wiegand number has even parity and the second half has odd parity. Only the 26-bit and 32-bit
// forms are known to follow this. decode() refuses the other lengths, because one wrong length bit would turn a 26-bit
// card into one of them and skip this check.
static bool securakey_parity_ok(const uint8_t *data) {
    const uint8_t length = data[0] ^ SECURAKEY_LENGTH_FLAG;
    if (length != 26 && length != 32) {
        return false;
    }
    const uint8_t start = SECURAKEY_NUMBER_END - length;
    return !securakey_odd(data, start, length / 2) && securakey_odd(data, start + length / 2, length / 2);
}

static bool securakey_describe(const uint8_t *data, lf_modulation_t *mod) {
    mod->frame_bits = securakey_is_short(data) ? SECURAKEY_SHORT_FRAME_BITS : SECURAKEY_FRAME_BITS;
    return true;
}

static bool securakey_encode(const uint8_t *data, uint8_t *frame) {
    if (!securakey_valid(data)) {
        return false;
    }
    const uint8_t count = securakey_is_short(data) ? SECURAKEY_SHORT_SIZE : SECURAKEY_DATA_SIZE;
    lf_bits_set(frame, 0, 11, SECURAKEY_START);
    for (uint8_t i = 0; i < count; i++) {
        lf_bits_set(frame, SECURAKEY_BYTE_BIT(i), 8, data[i]);
    }
    return true;
}

// The frame is always 96 bits. If the card is short, the last 32 bits are the start of its next frame.
static bool securakey_decode(const uint8_t *frame, uint8_t *data) {
    uint8_t bytes[SECURAKEY_DATA_SIZE] = {0};
    if (lf_bits_get(frame, 0, 11) != SECURAKEY_START) {
        return false;
    }
    bytes[0] = (uint8_t)lf_bits_get(frame, SECURAKEY_BYTE_BIT(0), 8);
    const bool is_short = securakey_is_short(bytes);
    const uint8_t count = is_short ? SECURAKEY_SHORT_SIZE : SECURAKEY_DATA_SIZE;
    for (uint8_t i = 0; i < count; i++) {
        bytes[i] = (uint8_t)lf_bits_get(frame, SECURAKEY_BYTE_BIT(i), 8);
        const bool has_marker = !is_short || i + 1 < SECURAKEY_SHORT_SIZE;
        if (has_marker && lf_bit_get(frame, SECURAKEY_BYTE_BIT(i) + 8)) {
            return false;
        }
    }
    if (!securakey_valid(bytes)) {
        return false;
    }
    if (is_short) {
        if (lf_bits_get(frame, SECURAKEY_SHORT_FRAME_BITS, 32) != lf_bits_get(frame, 0, 32)) {
            return false;
        }
    } else if (lf_bits_get(frame, 92, 4) != 0 || !securakey_parity_ok(bytes)) {
        return false;
    }
    memcpy(data, bytes, sizeof(bytes));
    return true;
}

// A short card with number 1337. A card of the longer form would need the unknown checksum.
static const uint8_t securakey_factory_data[SECURAKEY_DATA_SIZE] = {0x00, 0x00, 0x00, 0x00, 0x05, 0x39};

const protocol securakey = {
    .tag_type = TAG_TYPE_SECURAKEY,
    .data_size = SECURAKEY_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_ASK,
        .coding = LF_ASK_MANCHESTER,
        .bit_cycles = 40,
        .frame_bits = SECURAKEY_FRAME_BITS,
    },
    .encode = securakey_encode,
    .decode = securakey_decode,
    .describe = securakey_describe,
    .three_frames = true,
    .factory_data = securakey_factory_data,
};
