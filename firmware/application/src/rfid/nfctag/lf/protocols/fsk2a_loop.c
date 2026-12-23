#include "fsk2a_loop.h"

#include <string.h>

#include "fsktrim.h"

/*
 * FSK2a, RF/50: 0 is fc/8, 1 is fc/10. Bit boundaries use the tick
 * accumulator from pyramid.c (in carrier cycles), because a long zero run at a fixed 6 cycles
 * (48 ticks) per bit drifts by more than a bit over 32 bits.
 */
#define FSK2A_LOOP_TOP_0 (8)
#define FSK2A_LOOP_TOP_1 (10)
#define FSK2A_LOOP_BIT_TICKS (50)

nrf_pwm_values_wave_form_t g_fsk2a_loop_pwm_vals[FSK2A_LOOP_MAX_PERIODS] = {};

static nrf_pwm_sequence_t m_fsk2a_loop_pwm_seq = {
    .values.p_wave_form = g_fsk2a_loop_pwm_vals,
    .length = 0,
    .repeats = 0,
    .end_delay = 0,
};

uint16_t fsk2a_loop_bit_count(const uint8_t *data) {
    uint16_t per_bit = (data[3] & FSK2A_LOOP_FLAG_MANCHESTER) ? 2 : 1;
    return (uint16_t)data[1] + data[2] + (uint16_t)data[0] * per_bit;
}

bool fsk2a_loop_valid(const uint8_t *data) {
    if (data[0] == 0 || data[0] > FSK2A_LOOP_MAX_DATA_BITS) {
        return false;
    }
    if (data[3] & ~FSK2A_LOOP_FLAG_MANCHESTER) {
        return false;
    }
    return fsk2a_loop_bit_count(data) <= FSK2A_LOOP_MAX_BITS;
}

static void fsk2a_loop_emit(uint16_t *k, uint32_t *ticks, uint16_t *bit_index, bool bit) {
    uint16_t top = bit ? FSK2A_LOOP_TOP_1 : FSK2A_LOOP_TOP_0;
    uint32_t boundary = (uint32_t)(*bit_index + 1) * FSK2A_LOOP_BIT_TICKS;

    while (*ticks < boundary) {
        g_fsk2a_loop_pwm_vals[*k].channel_0 = top * LF_FSK_TICKS_PER_CYCLE / 2;
        g_fsk2a_loop_pwm_vals[*k].counter_top = top * LF_FSK_TICKS_PER_CYCLE;
        (*k)++;
        *ticks += top;
    }
    (*bit_index)++;
}

const nrf_pwm_sequence_t *fsk2a_loop_modulator(const uint8_t *data, bool zeros_last) {
    uint16_t k = 0;
    uint32_t ticks = 0;
    uint16_t bit_index = 0;
    bool manchester = (data[3] & FSK2A_LOOP_FLAG_MANCHESTER) != 0;
    const uint8_t *payload = data + 4;

    for (uint8_t i = 0; !zeros_last && i < data[1]; i++) {
        fsk2a_loop_emit(&k, &ticks, &bit_index, false);
    }
    for (uint8_t i = 0; i < data[2]; i++) {
        fsk2a_loop_emit(&k, &ticks, &bit_index, true);
    }
    for (uint8_t i = 0; i < data[0]; i++) {
        bool bit = ((payload[i >> 3] >> (7 - (i & 7))) & 1u) != 0;
        if (manchester) {
            fsk2a_loop_emit(&k, &ticks, &bit_index, bit);
            fsk2a_loop_emit(&k, &ticks, &bit_index, !bit);
        } else {
            fsk2a_loop_emit(&k, &ticks, &bit_index, bit);
        }
    }

    for (uint8_t i = 0; zeros_last && i < data[1]; i++) {
        fsk2a_loop_emit(&k, &ticks, &bit_index, false);
    }

    m_fsk2a_loop_pwm_seq.length = (uint16_t)(k * 4);
    return &m_fsk2a_loop_pwm_seq;
}
