#include "lf_wave.h"

#include "lf_modulation.h"

#define VALUES_PER_ENTRY (sizeof(nrf_pwm_values_wave_form_t) / sizeof(uint16_t))

static nrf_pwm_values_wave_form_t m_lf_wave[LF_WAVE_MAX_ENTRIES];

static nrf_pwm_sequence_t m_lf_wave_seq = {
    .values.p_wave_form = m_lf_wave,
};
// The same waveform in two parts: all entries but the last, and the last one written out
static nrf_pwm_sequence_t m_lf_wave_body = {
    .values.p_wave_form = m_lf_wave,
};
static nrf_pwm_sequence_t m_lf_wave_last;

// Only PSK uses repeats. With one entry per bit, a frame that may be written twice and at most 255 periods in a bit always
// fit. lf_wave_psk_periods() checks the room for more entries per bit.
_Static_assert(2 * LF_FRAME_MAX_BITS + 255 <= LF_WAVE_MAX_ENTRIES, "no room to write out the last bit");

nrf_pwm_values_wave_form_t *lf_wave_buffer(void) {
    return m_lf_wave;
}

const nrf_pwm_sequence_t *lf_wave_sequence(uint16_t entries, uint16_t repeats) {
    if (repeats > 0) {
        const uint16_t periods = repeats + 1;
        // One entry alone has no first part, so its copies replace it
        const uint16_t copies = entries > 1 ? entries : 0;
        const nrf_pwm_values_wave_form_t last = m_lf_wave[entries - 1];
        for (uint16_t i = 0; i < periods; i++) {
            m_lf_wave[copies + i] = last;
        }
        if (entries > 1) {
            m_lf_wave_body.length = (entries - 1) * VALUES_PER_ENTRY;
            m_lf_wave_body.repeats = repeats;
            m_lf_wave_last.values.p_wave_form = &m_lf_wave[copies];
            m_lf_wave_last.length = periods * VALUES_PER_ENTRY;
        } else {
            entries = periods;
            repeats = 0;
        }
    }
    m_lf_wave_seq.length = entries * VALUES_PER_ENTRY;
    m_lf_wave_seq.repeats = repeats;
    return &m_lf_wave_seq;
}

const nrf_pwm_sequence_t *lf_wave_body(void) {
    return &m_lf_wave_body;
}

const nrf_pwm_sequence_t *lf_wave_last_entry(void) {
    return &m_lf_wave_last;
}
