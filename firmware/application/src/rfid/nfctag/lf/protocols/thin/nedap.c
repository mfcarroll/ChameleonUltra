#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

// Nedap: ASK diphase at RF/64, 64 or 128 bits
//   bits 0 to 10     nine ones and two zeros
//   bits 11 to 14    subtype
//   bits 15 to 26    customer code
//   bits 27 to 62    the card number's last five digits, scrambled, with a checksum nibble after each of the first four
//   bit 63           even parity over bits 0 to 63
// Subtypes 8 to 11 have a sixth digit in front of the other five. Its code is at bits 19 to 22, inside the customer
// code, which leaves eight bits for the customer. This layout is from Proxmark's encoder. No sample card confirms it.
// A long card goes on:
//   bits 64 to 108   five bytes with a 0 before each: the card number again, then two bytes with no known meaning. The
//                    number has six digits here, two to a byte, and the last two digits go first
//   bits 109 to 127  a checksum over the five bytes, with zeros at bits 109, 110 and 118
// The slot data, most significant byte first:
//   byte 0           frame length in bits, 64 or 128
//   byte 1           subtype
//   bytes 2 to 3     customer code
//   bytes 4 to 6     card number
//   bytes 7 to 11    the five bytes of a long card in the order above, or zero
#define NEDAP_DATA_SIZE (12)
#define NEDAP_SHORT_BITS (64)
#define NEDAP_LONG_BITS (128)
#define NEDAP_FRAME_BYTES (NEDAP_LONG_BITS / 8)
#define NEDAP_DIGITS (6)

#define NEDAP_START (0x7FC)
#define NEDAP_HEAD_BITS (27)  // the start, the subtype and the customer code
#define NEDAP_DIGIT_POS(i) (NEDAP_HEAD_BITS + 8 * ((i) - 1))  // digits 1 to 5
#define NEDAP_LONG_POS (7)
#define NEDAP_LONG_BYTES (5)
#define NEDAP_BYTE_POS(i) (NEDAP_SHORT_BITS + 1 + 9 * (i))
#define NEDAP_CHECK_POS (111)

static const uint8_t nedap_digit_codes[10] = {8, 2, 1, 12, 4, 5, 10, 13, 0, 9};

static bool nedap_has_six_digits(uint8_t subtype) {
    return subtype >= 8 && subtype <= 11;
}

// The first digit's code moves on from a position that the customer code sets
static uint8_t nedap_first_position(uint32_t customer) {
    return (uint8_t)(((customer & 7) + 6) % 10);
}

// CRC-16/XMODEM over the lowest 40 bits
static uint16_t nedap_checksum(uint64_t bits) {
    uint16_t crc = 0;
    for (uint8_t i = 40; i > 0; i--) {
        const bool top = (crc >> 15) != ((bits >> (i - 1)) & 1);
        crc = (uint16_t)((crc << 1) ^ (top ? 0x1021 : 0));
    }
    return crc;
}

// The number in a long card's second part needs six decimal digits, and the first is 0 on a card with five. A short card
// has no second part.
static bool nedap_second_part_valid(const uint8_t *data) {
    const uint8_t *part = data + NEDAP_LONG_POS;
    if (data[0] == NEDAP_SHORT_BITS) {
        static const uint8_t none[NEDAP_LONG_BYTES] = {0};
        return memcmp(part, none, NEDAP_LONG_BYTES) == 0;
    }
    for (uint8_t i = 0; i < 3; i++) {
        if ((part[i] >> 4) > 9 || (part[i] & 0x0F) > 9) {
            return false;
        }
    }
    return data[0] == NEDAP_LONG_BITS && (nedap_has_six_digits(data[1]) || part[2] < 10);
}

static bool nedap_encode(const uint8_t *data, uint8_t *frame) {
    uint32_t customer = (uint32_t)data[2] << 8 | data[3];
    const uint32_t card = (uint32_t)data[4] << 16 | (uint32_t)data[5] << 8 | data[6];
    const bool six = nedap_has_six_digits(data[1]);
    if (data[1] > 0x0F || customer > (six ? 0xFF : 0xFFF) || card > (six ? 999999 : 99999) ||
        !nedap_second_part_valid(data)) {
        return false;
    }

    uint8_t codes[NEDAP_DIGITS];
    uint32_t divisor = six ? 100000 : 10000;
    uint8_t position = nedap_first_position(customer);
    for (uint8_t i = six ? 0 : 1; i < NEDAP_DIGITS; i++) {
        // Each digit moves on from the position of the one before
        position = (uint8_t)((position + 1 + card / divisor % 10) % 10);
        divisor /= 10;
        codes[i] = nedap_digit_codes[position];
    }
    if (six) {
        customer = (customer & 0xF0) << 4 | (uint32_t)codes[0] << 4 | (customer & 0x0F);
    }
    const uint32_t head = (uint32_t)NEDAP_START << 16 | (uint32_t)data[1] << 12 | customer;
    // The checksum covers the head from its last two ones on, and the digit codes
    uint64_t checked = head & 0xFFFFF;
    for (uint8_t i = 1; i < NEDAP_DIGITS; i++) {
        checked = checked << 4 | codes[i];
    }
    uint16_t checksum = nedap_checksum(checked);
    lf_bits_set(frame, 0, NEDAP_HEAD_BITS, head);
    for (uint8_t i = 1; i < NEDAP_DIGITS; i++) {
        const uint8_t check = i < 5 ? (checksum >> (16 - 4 * i)) & 0x0F : 0;
        lf_bits_set(frame, NEDAP_DIGIT_POS(i), 8, (uint32_t)codes[i] << 4 | check);
    }
    bool odd = false;
    for (uint8_t i = 0; i < NEDAP_SHORT_BITS - 1; i++) {
        odd ^= lf_bit_get(frame, i);
    }
    lf_bit_set(frame, NEDAP_SHORT_BITS - 1, odd);

    if (data[0] == NEDAP_SHORT_BITS) {
        // The second copy isn't played. It gives nedap_decode() the 128 bits that it needs.
        memcpy(frame + NEDAP_SHORT_BITS / 8, frame, NEDAP_SHORT_BITS / 8);
        return true;
    }
    checked = 0;
    for (uint8_t i = 0; i < NEDAP_LONG_BYTES; i++) {
        checked = checked << 8 | data[NEDAP_LONG_POS + i];
        lf_bits_set(frame, NEDAP_BYTE_POS(i), 8, data[NEDAP_LONG_POS + i]);
    }
    checksum = nedap_checksum(checked);
    // Seven bits of the checksum, a zero, and the other nine
    lf_bits_set(frame, NEDAP_CHECK_POS, 17, (uint32_t)(checksum >> 9) << 10 | (checksum & 0x1FF));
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
    const bool six = nedap_has_six_digits(card_data[1]);
    const uint32_t customer = six ? (head >> 4 & 0xF0) | (head & 0x0F) : head & 0xFFF;
    card_data[2] = (uint8_t)(customer >> 8);
    card_data[3] = (uint8_t)customer;
    uint32_t card = 0;
    uint8_t previous = nedap_first_position(customer);
    for (uint8_t i = six ? 0 : 1; i < NEDAP_DIGITS; i++) {
        const uint8_t code = i == 0 ? (head >> 4) & 0x0F : (uint8_t)lf_bits_get(frame, NEDAP_DIGIT_POS(i), 4);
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

    // Encoding the card again checks every fixed bit, both checksums and the parity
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
        // No LF_MODF_TWICE: the parity bit and the second checksum both make the number of level changes even
        .flags = LF_MODF_INVERT,
        .frame_bits = NEDAP_LONG_BITS,
    },
    .encode = nedap_encode,
    .decode = nedap_decode,
    .describe = nedap_describe,
    .factory_data = nedap_factory_data,
};
