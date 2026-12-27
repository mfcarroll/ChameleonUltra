#include "lf_carrier_look.h"

#include <string.h>

#include "app_util_platform.h"
#include "ble_main.h"
#include "bsp_delay.h"
#include "hw_connect.h"
#include "lf_drive_phase.h"
#include "nrf_gpio.h"
#include "nrf_saadc.h"
#include "nrf_timer.h"
#include "nrfx_lpcomp.h"
#include "nrfx_ppi.h"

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

// The count that lines a burst up with the carrier. The LF reader has TIMER2 and TIMER3, and the SoftDevice TIMER0.
#define COUNT NRF_TIMER1
#define COUNT_START NRF_TIMER_CC_CHANNEL0  // starts the burst
#define COUNT_NOW NRF_TIMER_CC_CHANNEL1
#define COUNT_END NRF_TIMER_CC_CHANNEL2    // the end of a capture
#define COUNT_WAKE NRF_TIMER_CC_CHANNEL3   // calls lf_drive_phase_step()
#define COUNT_START_EVENT nrf_timer_compare_event_get(COUNT_START)
// From reading the count to setting COUNT_START, lf_carrier_next() has to run
#define START_AHEAD_TICKS (1024u)
static bool m_count_ready = false;      // the PPI channels are allocated
static nrf_ppi_channel_t m_ppi_end;     // the SAADC's END captures COUNT_END
static nrf_ppi_channel_t m_ppi_start;   // COUNT_START starts the PWM
static uint32_t m_capture_end;          // COUNT_END of the last capture
static lf_carrier_crest_t m_crest;
static uint32_t m_loop_start;

static lf_carrier_result_t m_log[LF_CARRIER_LOG_N];
static uint8_t m_log_next = 0;
static uint8_t m_log_count = 0;

static bool wait_for(nrf_saadc_event_t event, uint32_t us) {
    for (uint32_t t = 0; t < us && !nrf_saadc_event_check(event); t += WAIT_US) {
        bsp_delay_us(WAIT_US);
    }
    return nrf_saadc_event_check(event);
}

typedef struct {
    uint32_t enable, inten, pselp, pseln, config, resolution, oversample, samplerate;
} saadc_setup_t;

// Sets up the SAADC for n samples of LF_RSSI and starts it. It sets the registers without the nrfx driver, whose battery
// setup has to come back unchanged, and which may not have started yet. Returns false if the SAADC doesn't start.
static bool saadc_begin(saadc_setup_t *was, nrf_saadc_value_t *buf, uint16_t n) {
    was->enable = NRF_SAADC->ENABLE;
    was->inten = NRF_SAADC->INTEN;
    was->pselp = NRF_SAADC->CH[0].PSELP;
    was->pseln = NRF_SAADC->CH[0].PSELN;
    was->config = NRF_SAADC->CH[0].CONFIG;
    was->resolution = NRF_SAADC->RESOLUTION;
    was->oversample = NRF_SAADC->OVERSAMPLE;
    was->samplerate = NRF_SAADC->SAMPLERATE;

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
    return wait_for(NRF_SAADC_EVENT_STARTED, 100);
}

static void saadc_end(const saadc_setup_t *was) {
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STOPPED);
    nrf_saadc_task_trigger(NRF_SAADC_TASK_STOP);
    (void)wait_for(NRF_SAADC_EVENT_STOPPED, 100);
    nrf_saadc_disable();
    NRF_SAADC->CH[0].PSELP = was->pselp;
    NRF_SAADC->CH[0].PSELN = was->pseln;
    NRF_SAADC->CH[0].CONFIG = was->config;
    NRF_SAADC->RESOLUTION = was->resolution;
    NRF_SAADC->OVERSAMPLE = was->oversample;
    NRF_SAADC->SAMPLERATE = was->samplerate;
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STARTED);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_END);
    nrf_saadc_event_clear(NRF_SAADC_EVENT_STOPPED);
    NRF_SAADC->INTENSET = was->inten;
    NRF_SAADC->ENABLE = was->enable;
}

// Takes n samples of LF_RSSI with LF_MOD on
static bool capture(nrf_saadc_value_t *buf, uint16_t n) {
    nrfx_lpcomp_disable();  // it shares the pin
    nrf_gpio_pin_set(LF_MOD);
    bsp_delay_us(SETTLE_US);

    saadc_setup_t was;
    bool done = saadc_begin(&was, buf, n);
    if (done) {
        nrf_saadc_task_trigger(NRF_SAADC_TASK_SAMPLE);  // the SAADC's own timer takes the rest
        done = wait_for(NRF_SAADC_EVENT_END, n * 10u + 200u);
        // Read this before the STOP task, which can raise END again. Only lf_carrier_find_crest() uses it.
        m_capture_end = nrf_timer_cc_read(COUNT, COUNT_END);
    }
    nrf_gpio_pin_clear(LF_MOD);
    saadc_end(&was);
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

static bool count_begin(void) {
    if (!m_count_ready) {
        if (nrfx_ppi_channel_alloc(&m_ppi_end) != NRFX_SUCCESS) {
            return false;
        }
        if (nrfx_ppi_channel_alloc(&m_ppi_start) != NRFX_SUCCESS) {
            nrfx_ppi_channel_free(m_ppi_end);
            return false;
        }
        m_count_ready = true;
    }
    nrf_timer_task_trigger(COUNT, NRF_TIMER_TASK_STOP);
    nrf_timer_mode_set(COUNT, NRF_TIMER_MODE_TIMER);
    nrf_timer_bit_width_set(COUNT, NRF_TIMER_BIT_WIDTH_32);
    nrf_timer_frequency_set(COUNT, NRF_TIMER_FREQ_16MHz);
    nrf_timer_task_trigger(COUNT, NRF_TIMER_TASK_CLEAR);
    nrf_timer_task_trigger(COUNT, NRF_TIMER_TASK_START);
    nrfx_ppi_channel_assign(m_ppi_end, nrf_saadc_event_address_get(NRF_SAADC_EVENT_END),
                            (uint32_t)nrf_timer_task_address_get(COUNT, nrf_timer_capture_task_get(COUNT_END)));
    nrfx_ppi_channel_enable(m_ppi_end);
    return true;
}

static void count_end(void) {
    nrf_timer_task_trigger(COUNT, NRF_TIMER_TASK_STOP);
    nrf_timer_task_trigger(COUNT, NRF_TIMER_TASK_SHUTDOWN);
}

static uint32_t count_now(void) {
    nrf_timer_task_trigger(COUNT, nrf_timer_capture_task_get(COUNT_NOW));
    return nrf_timer_cc_read(COUNT, COUNT_NOW);
}

bool lf_carrier_find_crest(int32_t ppm10) {
    nrf_saadc_value_t *samples, *work;
    if (!lf_adc_borrow(&samples, &work)) {
        return false;
    }
    bool found = false;
    if (count_begin()) {
        // END comes a fixed time after the last sample. PHASE_OFFSET in lf_emu_trim.c was measured with that delay in it.
        found = capture(samples, SKIP_N + LF_CARRIER_CREST_N) &&
                lf_carrier_crest(samples + SKIP_N, LF_CARRIER_LOOK_HZ, ppm10, m_capture_end, &m_crest);
        nrfx_ppi_channel_disable(m_ppi_end);
        if (!found) {
            count_end();
        }
    }
    lf_adc_return();
    return found;
}

void lf_carrier_start_loop(uint32_t start_task, uint8_t offset, uint32_t frame_ticks, uint16_t frames) {
    const int32_t start_offset = offset - lf_carrier_drift(&m_crest, frame_ticks, frames) / 2;
    // The channel goes on while COUNT_START holds a count that has passed. From then on, a match always starts the PWM.
    nrf_timer_cc_write(COUNT, COUNT_START, count_now() - 1u);
    nrf_timer_event_clear(COUNT, COUNT_START_EVENT);
    nrfx_ppi_channel_assign(m_ppi_start, (uint32_t)nrf_timer_event_address_get(COUNT, COUNT_START_EVENT), start_task);
    nrfx_ppi_channel_enable(m_ppi_start);
    while (!nrf_timer_event_check(COUNT, COUNT_START_EVENT)) {
        const uint32_t at = lf_carrier_next(&m_crest, start_offset, count_now() + START_AHEAD_TICKS);
        nrf_timer_cc_write(COUNT, COUNT_START, at);
        m_loop_start = at;
        // If an interrupt made the write come too late, the count passes without a match, and the loop picks a later crest
        while ((int32_t)(count_now() - at) <= 0) {
        }
    }
    nrfx_ppi_channel_disable(m_ppi_start);
}

void lf_carrier_start_burst(uint32_t start_task, uint8_t offset, uint32_t frame_ticks, uint16_t frames) {
    lf_carrier_start_loop(start_task, offset, frame_ticks, frames);
    count_end();
}

uint32_t lf_carrier_loop_start(void) {
    return m_loop_start;
}

uint32_t lf_carrier_count(void) {
    return count_now();
}

void lf_carrier_wake_at(uint32_t count) {
    nrf_timer_cc_write(COUNT, COUNT_WAKE, count);
    nrf_timer_event_clear(COUNT, nrf_timer_compare_event_get(COUNT_WAKE));
    nrf_timer_int_enable(COUNT, nrf_timer_compare_int_get(COUNT_WAKE));
    NRFX_IRQ_PRIORITY_SET(TIMER1_IRQn, APP_IRQ_PRIORITY_LOW);
    NRFX_IRQ_ENABLE(TIMER1_IRQn);
}

static saadc_setup_t m_sampling_was;
static nrf_saadc_value_t *m_samples;
static bool m_sampling = false;  // lf_carrier_sample_start() has the SAADC

static void sampling_stop(void) {
    if (m_sampling) {
        nrfx_ppi_channel_disable(m_ppi_end);
        saadc_end(&m_sampling_was);
        m_sampling = false;
        lf_adc_return();
    }
}

void lf_carrier_wake_stop(void) {
    NRFX_IRQ_DISABLE(TIMER1_IRQn);
    nrf_timer_int_disable(COUNT, nrf_timer_compare_int_get(COUNT_WAKE));
    NRFX_IRQ_PENDING_CLEAR(TIMER1_IRQn);
    sampling_stop();
    count_end();
}

void TIMER1_IRQHandler(void) {
    nrf_timer_event_clear(COUNT, nrf_timer_compare_event_get(COUNT_WAKE));
    lf_drive_phase_step();
}

bool lf_carrier_sample_start(uint16_t n) {
    nrf_saadc_value_t *unused;
    if (!lf_adc_borrow(&m_samples, &unused)) {
        return false;
    }
    m_sampling = true;
    if (!saadc_begin(&m_sampling_was, m_samples, n)) {
        sampling_stop();
        return false;
    }
    nrfx_ppi_channel_enable(m_ppi_end);  // lf_carrier_find_crest() has assigned it
    nrf_saadc_task_trigger(NRF_SAADC_TASK_SAMPLE);  // the SAADC's own timer takes the rest
    return true;
}

bool lf_carrier_sample_end(int16_t *x, uint16_t n, uint32_t *last) {
    if (!m_sampling) {
        return false;
    }
    const bool done = nrf_saadc_event_check(NRF_SAADC_EVENT_END);
    *last = nrf_timer_cc_read(COUNT, COUNT_END);  // before the STOP task, as in capture()
    memcpy(x, m_samples, n * sizeof(x[0]));
    sampling_stop();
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
