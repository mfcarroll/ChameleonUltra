#include "fsktrim.h"

int32_t lf_fsk_prepare(nrf_pwm_values_wave_form_t *v, size_t k, int32_t trim, uint32_t *frame_ticks) {
    uint64_t nominal = 0;
    for (size_t i = 0; i < k; i++) {
        // the nearest whole carrier cycle: a trimmed period is off by a few ticks at most
        const uint16_t top = (uint16_t)(((v[i].counter_top + LF_FSK_TICKS_PER_CYCLE / 2) / LF_FSK_TICKS_PER_CYCLE) *
                                        LF_FSK_TICKS_PER_CYCLE);
        v[i].counter_top = top;
        v[i].channel_0 = top / 2;
        nominal += top;
    }
    const int32_t lim = (int32_t)(nominal * LF_FSK_TRIM_MAX_PPM / 1000000u);
    if (trim > lim) {
        trim = lim;
    } else if (trim < -lim) {
        trim = -lim;
    }
    const uint32_t n = (uint32_t)(trim < 0 ? -trim : trim);
    if (n != 0) {
        // In proportion to each period's length, so every edge stays within a tick of the whole waveform scaled
        uint32_t prev = 0;
        uint64_t upto = 0;
        for (size_t i = 0; i < k; i++) {
            upto += v[i].counter_top;
            const uint32_t next = (uint32_t)((upto * n) / nominal);
            const uint16_t adj = (uint16_t)(next - prev);
            prev = next;
            v[i].counter_top = (uint16_t)(trim > 0 ? v[i].counter_top - adj : v[i].counter_top + adj);
        }
    }
    if (frame_ticks != NULL) {
        *frame_ticks = (uint32_t)(trim > 0 ? nominal - n : nominal + n);
    }
    return trim;
}

bool g_lf_fsk_exact_bits = false;

void lf_fsk_emit_bit(nrf_pwm_values_wave_form_t *v, uint16_t *k, lf_fsk_bitclock_t *c, uint16_t top, uint16_t loops,
                     uint16_t bit_cycles) {
    const uint32_t target = (c->bits + 1) * bit_cycles;
    for (uint16_t n = 0; g_lf_fsk_exact_bits ? c->cycles + top / 2 < target : n < loops; n++) {
        v[*k].channel_0 = top * LF_FSK_TICKS_PER_CYCLE / 2;
        v[*k].counter_top = top * LF_FSK_TICKS_PER_CYCLE;
        (*k)++;
        c->cycles += top;
    }
    c->bits++;
}
