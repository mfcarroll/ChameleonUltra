#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// Nedap: ASK diphase at RF/64, 64 or 128 bits
//   bits 0 to 10     nine ones and two zeros
//   bits 11 to 14    subtype
//   bits 15 to 26    customer code
//   bits 27 to 62    the card number's five digits, scrambled, with a checksum nibble after each of the first four
//   bit 63           even parity over bits 0 to 63
// A long card goes on:
//   bits 64 to 126   seven bytes with a 0 before each: a second card number, then four bytes with no known meaning. The
//                    second number has six digits, two to a byte, and the last two digits go first
//   bit 127          even parity over bits 64 to 127
// The second number isn't always the first one: one of Proxmark's sample cards has another first digit there.
// The slot data, most significant byte first:
//   byte 0           frame length in bits, 64 or 128
//   byte 1           subtype
//   bytes 2 to 3     customer code
//   bytes 4 to 6     card number
//   bytes 7 to 13    the seven bytes of a long card in the order above, or zero
#define NEDAP_DATA_SIZE (14)
#define NEDAP_SHORT_BITS (64)
#define NEDAP_LONG_BITS (128)
#define NEDAP_FRAME_BYTES (NEDAP_LONG_BITS / 8)
#define NEDAP_DIGITS (5)
#define NEDAP_CARD_MAX (99999)

#define NEDAP_START (0x7FC)
#define NEDAP_HEAD_BITS (27)  // the start, the subtype and the customer code
#define NEDAP_DIGIT_POS(i) (NEDAP_HEAD_BITS + 8 * (i))
#define NEDAP_LONG_POS (7)
#define NEDAP_LONG_BYTES (7)
#define NEDAP_BYTE_POS(i) (NEDAP_SHORT_BITS + 1 + 9 * (i))

static const uint8_t nedap_digit_codes[10] = {8, 2, 1, 12, 4, 5, 10, 13, 0, 9};

// CRC-16/XMODEM over the lowest 40 bits
static uint16_t nedap_checksum(uint64_t bits) {
    uint16_t crc = 0;
    for (uint8_t i = 40; i > 0; i--) {
        const bool top = (crc >> 15) != ((bits >> (i - 1)) & 1);
        crc = (uint16_t)((crc << 1) ^ (top ? 0x1021 : 0));
    }
    return crc;
}

static void nedap_set_parity(uint8_t *frame, uint16_t pos) {
    bool odd = false;
    for (uint16_t i = pos; i < pos + 63; i++) {
        odd ^= lf_bit_get(frame, i);
    }
    lf_bit_set(frame, pos + 63, odd);
}

// A long card needs six decimal digits, the first of them 0. A short card has no second part.
static bool nedap_second_part_valid(const uint8_t *data) {
    const uint8_t *part = data + NEDAP_LONG_POS;
    if (data[0] == NEDAP_SHORT_BITS) {
        static const uint8_t none[NEDAP_LONG_BYTES] = {0};
        return memcmp(part, none, NEDAP_LONG_BYTES) == 0;
    }
    return data[0] == NEDAP_LONG_BITS && (part[0] >> 4) < 10 && (part[0] & 0x0F) < 10 && (part[1] >> 4) < 10 &&
           (part[1] & 0x0F) < 10 && part[2] < 10;
}

static bool nedap_encode(const uint8_t *data, uint8_t *frame) {
    const uint32_t customer = (uint32_t)data[2] << 8 | data[3];
    const uint32_t card = (uint32_t)data[4] << 16 | (uint32_t)data[5] << 8 | data[6];
    if (data[1] > 0x0F || customer > 0xFFF || card > NEDAP_CARD_MAX || !nedap_second_part_valid(data)) {
        return false;
    }

    const uint32_t head = (uint32_t)NEDAP_START << 16 | (uint32_t)data[1] << 12 | customer;
    // The checksum covers the head from its last two ones on, and the digit codes
    uint64_t checked = head & 0xFFFFF;
    uint8_t codes[NEDAP_DIGITS];
    uint32_t divisor = 10000;
    uint8_t position = 9;
    for (uint8_t i = 0; i < NEDAP_DIGITS; i++) {
        // Each digit moves on from the position of the one before
        position = (uint8_t)((position + 1 + card / divisor % 10) % 10);
        divisor /= 10;
        codes[i] = nedap_digit_codes[position];
        checked = checked << 4 | codes[i];
    }
    const uint16_t checksum = nedap_checksum(checked);
    lf_bits_set(frame, 0, NEDAP_HEAD_BITS, head);
    for (uint8_t i = 0; i < NEDAP_DIGITS; i++) {
        const uint8_t check = i < 4 ? (checksum >> (12 - 4 * i)) & 0x0F : 0;
        lf_bits_set(frame, NEDAP_DIGIT_POS(i), 8, (uint32_t)codes[i] << 4 | check);
    }
    nedap_set_parity(frame, 0);

    if (data[0] == NEDAP_SHORT_BITS) {
        // The second copy isn't played. It gives nedap_decode() the 128 bits that it needs.
        memcpy(frame + NEDAP_SHORT_BITS / 8, frame, NEDAP_SHORT_BITS / 8);
        return true;
    }
    for (uint8_t i = 0; i < NEDAP_LONG_BYTES; i++) {
        lf_bits_set(frame, NEDAP_BYTE_POS(i), 8, data[NEDAP_LONG_POS + i]);
    }
    nedap_set_parity(frame, NEDAP_SHORT_BITS);
    return true;
}

// Takes 128 bits for both lengths. A short card fills them with two copies of its frame.
static bool nedap_decode(const uint8_t *frame, uint8_t *data) {
    const uint32_t head = lf_bits_get(frame, 0, NEDAP_HEAD_BITS);
    if (head >> 16 != NEDAP_START) {
        return false;
    }
    uint8_t card_data[NEDAP_DATA_SIZE] = {0};
    // A short card has a 1 here, the start of the next copy
    const bool is_long = !lf_bit_get(frame, NEDAP_SHORT_BITS);
    card_data[0] = is_long ? NEDAP_LONG_BITS : NEDAP_SHORT_BITS;
    card_data[1] = (head >> 12) & 0x0F;
    card_data[2] = (head >> 8) & 0x0F;
    card_data[3] = (uint8_t)head;
    uint32_t card = 0;
    uint8_t previous = 9;
    for (uint8_t i = 0; i < NEDAP_DIGITS; i++) {
        const uint8_t code = (uint8_t)lf_bits_get(frame, NEDAP_DIGIT_POS(i), 4);
        uint8_t position = 0;
        while (position < sizeof(nedap_digit_codes) && nedap_digit_codes[position] != code) {
            position++;
        }
        if (position == sizeof(nedap_digit_codes)) {
            return false;
        }
        card = card * 10 + (position + 9 - previous) % 10;
        previous = position;
    }
    card_data[4] = (uint8_t)(card >> 16);
    card_data[5] = (uint8_t)(card >> 8);
    card_data[6] = (uint8_t)card;
    for (uint8_t i = 0; is_long && i < NEDAP_LONG_BYTES; i++) {
        card_data[NEDAP_LONG_POS + i] = (uint8_t)lf_bits_get(frame, NEDAP_BYTE_POS(i), 8);
    }

    // Encoding the card again checks every fixed bit, the checksum and the parity
    uint8_t again[LF_FRAME_MAX_BYTES] = {0};
    if (!nedap_encode(card_data, again) || memcmp(again, frame, NEDAP_FRAME_BYTES) != 0) {
        return false;
    }
    memcpy(data, card_data, NEDAP_DATA_SIZE);
    return true;
}

static bool nedap_describe(const uint8_t *data, lf_modulation_t *mod) {
    mod->frame_bits = data[0];
    return data[0] == NEDAP_SHORT_BITS || data[0] == NEDAP_LONG_BITS;
}

// Subtype 1, customer code 101, card 1337, 64 bits
static const uint8_t nedap_factory_data[NEDAP_DATA_SIZE] = {
    NEDAP_SHORT_BITS, 0x01, 0x00, 0x65, 0x00, 0x05, 0x39,
};

const protocol nedap = {
    .tag_type = TAG_TYPE_NEDAP,
    .data_size = NEDAP_DATA_SIZE,
    .mod =
    {
        .modulation = LF_MODULATION_ASK,
        .coding = LF_ASK_BIPHASE,
        .bit_cycles = 64,
        // No LF_MODF_TWICE: the parity makes the number of level changes even
        .flags = LF_MODF_INVERT,
        .frame_bits = NEDAP_LONG_BITS,
    },
    .encode = nedap_encode,
    .decode = nedap_decode,
    .describe = nedap_describe,
    .factory_data = nedap_factory_data,
};
