#include "lf_carrier_look.h"

#include "ble_main.h"
#include "bsp_delay.h"
#include "hw_connect.h"
#include "nrf_gpio.h"
#include "nrf_saadc.h"
#include "nrfx_lpcomp.h"

// LF_MOD's time to pull LF_RSSI down to a steady level
#define SETTLE_US (300)
// The first sample after a field comes up can be far too large, so a capture starts with a few that nobody reads
#define SKIP_N (4u)
// LPCOMP's input n and the SAADC's input AINn are the same pin
#define RSSI_INPUT ((nrf_saadc_input_t)(NRF_SAADC_INPUT_AIN0 + LF_RSSI))
#define WAIT_US (10u)

_Static_assert(SKIP_N + LF_CARRIER_LOOK_N <= LF_ADC_BUF_SIZE, "a look doesn't fit the SAADC's buffer");
_Static_assert(LF_CARRIER_WORK_N * sizeof(float) <= LF_ADC_BUF_SIZE * sizeof(nrf_saadc_value_t),
               "the work floats don't fit the SAADC's other buffer");

static lf_carrier_result_t m_log[LF_CARRIER_LOG_N];
static uint8_t m_log_next = 0;
static uint8_t m_log_count = 0;

static bool wait_for(nrf_saadc_event_t event, uint32_t us) {
    for (uint32_t t = 0; t < us && !nrf_saadc_event_check(event); t += WAIT_US) {
        bsp_delay_us(WAIT_US);
    }
    return nrf_saadc_event_check(event);
}

// Takes n samples of LF_RSSI with LF_MOD on. It sets the SAADC's registers without the nrfx driver, whose battery
// setup has to come back unchanged, and which may not have started yet.
static bool capture(nrf_saadc_value_t *buf, uint16_t n) {
    nrfx_lpcomp_disable();  // it shares the pin
    nrf_gpio_pin_set(LF_MOD);
    bsp_delay_us(SETTLE_US);

    const uint32_t enable = NRF_SAADC->ENABLE;
    const uint32_t inten = NRF_SAADC->INTEN;
    const uint32_t pselp = NRF_SAADC->CH[0].PSELP;
    const uint32_t pseln = NRF_SAADC->CH[0].PSELN;
    const uint32_t config = NRF_SAADC->CH[0].CONFIG;
    const uint32_t resolution = NRF_SAADC->RESOLUTION;
    const uint32_t oversample = NRF_SAADC->OVERSAMPLE;
    const uint32_t samplerate = NRF_SAADC->SAMPLERATE;

    nrf_saadc_int_disable(NRF_SAADC_INT_ALL);
    nrf_saadc_disable();
    nrf_saadc_resolution_set(NRF_SAADC_RESOLUTION_14BIT);
    nrf_saadc_oversample_set(NRF_SAADC_OVERSAMPLE_DISABLED);
    nrf_saadc_channel_config_t ch = NRFX_SAADC_DEFAULT_CHANNEL_CONFIG_SE(RSSI_INPUT);
    ch.acq_time = NRF_SAADC_ACQTIME_5US;
    nrf_saadc_channel_init(0, &ch);
    nrf_saadc_continuous_mode_enable(LF_CARRIER_SAADC_CC);
    nrf_saadc_enable();
    nrf_saadc_buffer_init(buf, n);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STARTED);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_END);
    nrf_saadc_task_trigger(NRF_SAADC_TASK_START);
    bool done = wait_for(NRF_SAADC_EVENT_STARTED, 100);
    if (done) {
        nrf_saadc_task_trigger(NRF_SAADC_TASK_SAMPLE);  // the SAADC's own timer takes the rest
        done = wait_for(NRF_SAADC_EVENT_END, n * 10u + 200u);
    }
    nrf_gpio_pin_clear(LF_MOD);

    nrf_saadc_event_clear(NRF_SAADC_EVENT_STOPPED);
    nrf_saadc_task_trigger(NRF_SAADC_TASK_STOP);
    (void)wait_for(NRF_SAADC_EVENT_STOPPED, 100);
    nrf_saadc_disable();
    NRF_SAADC->CH[0].PSELP = pselp;
    NRF_SAADC->CH[0].PSELN = pseln;
    NRF_SAADC->CH[0].CONFIG = config;
    NRF_SAADC->RESOLUTION = resolution;
    NRF_SAADC->OVERSAMPLE = oversample;
    NRF_SAADC->SAMPLERATE = samplerate;
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STARTED);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_END);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STOPPED);
    NRF_SAADC->INTENSET = inten;
    NRF_SAADC->ENABLE = enable;
    return done;
}

bool lf_carrier_look(lf_carrier_result_t *r) {
    nrf_saadc_value_t *samples, *work;
    if (!lf_adc_borrow(&samples, &work)) {
        return false;
    }
    const bool done = capture(samples, SKIP_N + LF_CARRIER_LOOK_N);
    if (done) {
        lf_carrier_estimate(samples + SKIP_N, LF_CARRIER_LOOK_HZ, (float *)work, r);
        m_log[m_log_next] = *r;
        m_log_next = (m_log_next + 1) % LF_CARRIER_LOG_N;
        m_log_count += m_log_count < LF_CARRIER_LOG_N;
    }
    lf_adc_return();
    return done;
}

bool lf_carrier_check(int32_t learned_ppm10, bool *differs) {
    nrf_saadc_value_t *samples, *work;
    if (!lf_adc_borrow(&samples, &work)) {
        return false;
    }
    const bool done = capture(samples, SKIP_N + LF_CARRIER_CHECK_N);
    if (done) {
        uint16_t ripple;
        *differs = lf_carrier_differs(samples + SKIP_N, LF_CARRIER_LOOK_HZ, learned_ppm10, &ripple);
    }
    lf_adc_return();
    return done;
}

uint8_t lf_carrier_log(lf_carrier_result_t looks[LF_CARRIER_LOG_N]) {
    for (uint8_t i = 0; i < m_log_count; i++) {
        looks[i] = m_log[(m_log_next + LF_CARRIER_LOG_N - 1 - i) % LF_CARRIER_LOG_N];
    }
    return m_log_count;
}
