#pragma once

#include <stdbool.h>
#include <stdint.h>

// Bit access for LF frames. Position 0 is the most significant bit of buf[0].

static inline bool lf_bit_get(const uint8_t *buf, uint16_t pos) {
    return (buf[pos / 8] >> (7 - (pos % 8))) & 1u;
}

static inline void lf_bit_set(uint8_t *buf, uint16_t pos, bool bit) {
    const uint8_t mask = (uint8_t)(0x80u >> (pos % 8));
    if (bit) {
        buf[pos / 8] |= mask;
    } else {
        buf[pos / 8] &= (uint8_t)~mask;
    }
}

// count: up to 32. The field's first bit becomes the most significant bit of the result.
static inline uint32_t lf_bits_get(const uint8_t *buf, uint16_t pos, uint8_t count) {
    uint32_t value = 0;
    for (uint8_t i = 0; i < count; i++) {
        value = (value << 1) | lf_bit_get(buf, (uint16_t)(pos + i));
    }
    return value;
}

// count: up to 32. The most significant of the count bits goes first.
static inline void lf_bits_set(uint8_t *buf, uint16_t pos, uint8_t count, uint32_t value) {
    for (uint8_t i = 0; i < count; i++) {
        lf_bit_set(buf, (uint16_t)(pos + i), (value >> (count - 1 - i)) & 1u);
    }
}
