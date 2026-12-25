#include "lf_wave.h"

static nrf_pwm_values_wave_form_t m_lf_wave[LF_WAVE_MAX_ENTRIES];

static nrf_pwm_sequence_t m_lf_wave_seq = {
    .values.p_wave_form = m_lf_wave,
};

nrf_pwm_values_wave_form_t *lf_wave_buffer(void) {
    return m_lf_wave;
}

const nrf_pwm_sequence_t *lf_wave_sequence(uint16_t entries, uint16_t repeats) {
    m_lf_wave_seq.length = entries * (sizeof(m_lf_wave[0]) / sizeof(uint16_t));
    m_lf_wave_seq.repeats = repeats;
    return &m_lf_wave_seq;
}
