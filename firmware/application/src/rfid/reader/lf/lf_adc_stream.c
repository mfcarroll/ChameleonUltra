#include "lf_adc_stream.h"

#include "lf_125khz_radio.h"

// The newest batch of samples, in the ADC driver's own buffer. The driver has two buffers and fills them in turn, so the
// batch stays intact until the next one is complete. While a stream runs, only the interrupt writes these.
static const nrf_saadc_value_t *volatile m_batch;
static volatile size_t m_batch_size;
static volatile uint32_t m_batch_count;

static void batch_cb(nrf_saadc_value_t *samples, size_t size) {
    m_batch = samples;
    m_batch_size = size;
    m_batch_count++;
}

void lf_adc_stream_start(lf_adc_stream_t *s) {
    s->batches = 0;
    m_batch_count = 0;
    lf_125khz_radio_saadc_enable(batch_cb);
}

void lf_adc_stream_stop(void) {
    lf_125khz_radio_saadc_disable();
}

bool lf_adc_stream_poll(lf_adc_stream_t *s, uint8_t *data) {
    const uint32_t number = m_batch_count;
    if (number == s->batches) {
        return false;
    }
    if (number != s->batches + 1) {
        s->lost(s->demod);
    }
    s->batches = number;

    const nrf_saadc_value_t *samples = m_batch;
    const size_t size = m_batch_size;
    for (size_t i = 0; i < size; i++) {
        // The ADC can read slightly below zero
        const uint16_t sample = samples[i] > 0 ? (uint16_t)samples[i] : 0;
        // If the next batch arrives first, the ADC is overwriting this one, and the rest of it is lost
        if (m_batch_count != number) {
            s->lost(s->demod);
            return false;
        }
        if (s->feed(s->demod, sample, data)) {
            return true;
        }
    }
    return false;
}
