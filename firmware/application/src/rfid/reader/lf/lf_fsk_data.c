#include "bsp_time.h"
#include "bsp_wdt.h"
#include "lf_125khz_radio.h"
#include "lf_fsk_demod.h"
#include "lf_reader_data.h"

// The newest batch of samples, in the ADC driver's own buffer. The driver has two buffers and fills them in turn, so the
// batch stays intact until the next one is complete. While a read runs, only the interrupt writes these.
static const nrf_saadc_value_t *volatile m_batch;
static volatile size_t m_batch_size;
static volatile uint32_t m_batch_count;

static void batch_cb(nrf_saadc_value_t *samples, size_t size) {
    m_batch = samples;
    m_batch_size = size;
    m_batch_count++;
}

// Feeds batch number `number` to the demodulator. Returns true once it has a card. If the next batch arrives first, the
// ADC is overwriting this one, and the rest of it is lost.
static bool feed_batch(lf_fsk_demod_t *demod, uint32_t number, uint8_t *data) {
    const nrf_saadc_value_t *samples = m_batch;
    const size_t size = m_batch_size;
    for (size_t i = 0; i < size; i++) {
        // The ADC can read slightly below zero
        const uint16_t sample = samples[i] > 0 ? (uint16_t)samples[i] : 0;
        if (m_batch_count != number) {
            lf_fsk_demod_break(demod);
            return false;
        }
        if (lf_fsk_demod_feed(demod, sample, data)) {
            return true;
        }
    }
    return false;
}

bool lf_fsk_read(const protocol *p, uint8_t *data, uint32_t timeout_ms) {
    lf_fsk_demod_t demod;
    if (!lf_fsk_demod_start(&demod, p)) {
        lf_fsk_demod_stop(&demod);
        return false;
    }

    m_batch_count = 0;
    lf_125khz_radio_saadc_enable(batch_cb);
    start_lf_125khz_radio();

    bool found = false;
    uint32_t done = 0;
    autotimer *timer = bsp_obtain_timer(0);
    while (!found && NO_TIMEOUT_1MS(timer, timeout_ms)) {
        const uint32_t number = m_batch_count;
        if (number != done) {
            if (number != done + 1) {
                lf_fsk_demod_break(&demod);
            }
            done = number;
            found = feed_batch(&demod, number, data);
        }
        bsp_wdt_feed();
    }

    bsp_return_timer(timer);
    stop_lf_125khz_radio();
    lf_125khz_radio_saadc_disable();
    lf_fsk_demod_stop(&demod);
    return found;
}
