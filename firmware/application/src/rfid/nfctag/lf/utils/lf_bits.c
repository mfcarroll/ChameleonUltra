#include "lf_bits.h"

uint32_t lf_bits_get(const uint8_t *buf, uint16_t pos, uint8_t count) {
    uint32_t value = 0;
    for (uint8_t i = 0; i < count; i++) {
        value = (value << 1) | lf_bit_get(buf, (uint16_t)(pos + i));
    }
    return value;
}

void lf_bits_set(uint8_t *buf, uint16_t pos, uint8_t count, uint32_t value) {
    for (uint8_t i = 0; i < count; i++) {
        lf_bit_set(buf, (uint16_t)(pos + i), (value >> (count - 1 - i)) & 1u);
    }
}
