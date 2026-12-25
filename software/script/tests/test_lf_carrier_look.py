#!/usr/bin/env python3
"""
Host test for lf_carrier_look.c: a model of the SAADC samples a carrier's ripple while LF_MOD is on.

The test checks who owns the SAADC, that the battery reading gets its registers back, and that each way to fail ends with
LF_MOD low.
"""

import unittest

from lf_host import compile_and_run
from test_lf_commands import source_text

HEADERS = {
    "ble_main.h": r"""
#pragma once
#include <stdbool.h>
#include <stdint.h>
typedef int16_t nrf_saadc_value_t;
#define LF_ADC_BUF_SIZE 2048
bool lf_adc_borrow(nrf_saadc_value_t **a, nrf_saadc_value_t **b);
void lf_adc_return(void);
""",
    "bsp_delay.h": "#pragma once\n#include <stdint.h>\nvoid bsp_delay_us(uint32_t us);\n",
    "hw_connect.h": "#pragma once\n#define LF_MOD 7\n#define LF_RSSI 2\n",
    "nrf_gpio.h": r"""
#pragma once
#include <stdint.h>
void nrf_gpio_pin_set(uint32_t pin);
void nrf_gpio_pin_clear(uint32_t pin);
""",
    "nrfx_lpcomp.h": "#pragma once\nvoid nrfx_lpcomp_disable(void);\n",
    "nrf_saadc.h": r"""
#pragma once
#include <stdbool.h>
#include <stdint.h>
typedef struct {
    uint32_t ENABLE, INTEN, RESOLUTION, OVERSAMPLE, SAMPLERATE;
    struct { uint32_t PSELP, PSELN, CONFIG; } CH[1];
    uint32_t INTENSET;
} NRF_SAADC_Type;
extern NRF_SAADC_Type saadc;
#define NRF_SAADC (&saadc)
typedef enum { NRF_SAADC_EVENT_STARTED, NRF_SAADC_EVENT_END, NRF_SAADC_EVENT_STOPPED } nrf_saadc_event_t;
typedef enum { NRF_SAADC_TASK_START, NRF_SAADC_TASK_SAMPLE, NRF_SAADC_TASK_STOP } nrf_saadc_task_t;
typedef uint32_t nrf_saadc_input_t;
typedef struct { uint32_t pin_p, acq_time; } nrf_saadc_channel_config_t;
#define NRF_SAADC_INPUT_AIN0 1
#define NRF_SAADC_INT_ALL 0xFFFFFFFFu
#define NRF_SAADC_RESOLUTION_14BIT 3
#define NRF_SAADC_OVERSAMPLE_DISABLED 0
#define NRF_SAADC_ACQTIME_5US 1
#define NRFX_SAADC_DEFAULT_CHANNEL_CONFIG_SE(pin) {.pin_p = (pin)}
static inline void nrf_saadc_int_disable(uint32_t mask) { saadc.INTEN &= ~mask; }
static inline void nrf_saadc_disable(void) { saadc.ENABLE = 0; }
static inline void nrf_saadc_enable(void) { saadc.ENABLE = 1; }
static inline void nrf_saadc_resolution_set(uint32_t r) { saadc.RESOLUTION = r; }
static inline void nrf_saadc_oversample_set(uint32_t o) { saadc.OVERSAMPLE = o; }
static inline void nrf_saadc_continuous_mode_enable(uint32_t cc) { saadc.SAMPLERATE = 0x1000 | cc; }
static inline void nrf_saadc_channel_init(uint8_t channel, const nrf_saadc_channel_config_t *c) {
    saadc.CH[channel].PSELP = c->pin_p;
    saadc.CH[channel].PSELN = 0;
    saadc.CH[channel].CONFIG = c->acq_time << 16;
}
void nrf_saadc_buffer_init(int16_t *buf, uint32_t n);
void nrf_saadc_event_clear(nrf_saadc_event_t event);
bool nrf_saadc_event_check(nrf_saadc_event_t event);
void nrf_saadc_task_trigger(nrf_saadc_task_t task);
""",
}

TEST = r"""
#include <assert.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "ble_main.h"
#include "bsp_delay.h"
#include "hw_connect.h"
#include "lf_carrier_look.h"
#include "nrf_gpio.h"
#include "nrf_saadc.h"
#include "nrfx_lpcomp.h"

NRF_SAADC_Type saadc;
#define ADC_BUF_COUNT 2
#define ADC_BUF_SIZE LF_ADC_BUF_SIZE
typedef void (*lf_adc_callback_t)(nrf_saadc_value_t *, size_t);
static nrf_saadc_value_t adc_buf[ADC_BUF_COUNT][ADC_BUF_SIZE] __attribute__((aligned(4)));
static lf_adc_callback_t m_lf_adc_callback;
static volatile bool m_lf_adc_lent;
@BORROW@

static bool lpcomp, mod, events[3], starts = true, ends = true;
static uint32_t now_us, mod_since, end_at;
static int16_t *dma;
static uint32_t dma_n;
static double ppm = -108.6;

void bsp_delay_us(uint32_t us) {
    assert(m_lf_adc_lent);  // the battery reading could interrupt here
    now_us += us;
    if (end_at != 0 && now_us >= end_at) {
        // The first sample after the field came up is far too large
        for (uint32_t i = 0; i < dma_n; i++) {
            const double t = i * 158.0 / 16e6;
            dma[i] = i == 0 ? 9000 : (int16_t)lround(3000 + 300 * cos(2 * M_PI * 125000 * (1 + ppm / 1e6) * t));
        }
        events[NRF_SAADC_EVENT_END] = ends;
        end_at = 0;
    }
}
void nrfx_lpcomp_disable(void) { lpcomp = false; }
void nrf_gpio_pin_set(uint32_t pin) { assert(pin == LF_MOD); mod = true; mod_since = now_us; }
void nrf_gpio_pin_clear(uint32_t pin) { assert(pin == LF_MOD); mod = false; }
void nrf_saadc_buffer_init(int16_t *buf, uint32_t n) { dma = buf; dma_n = n; }
void nrf_saadc_event_clear(nrf_saadc_event_t event) { events[event] = false; }
bool nrf_saadc_event_check(nrf_saadc_event_t event) { return events[event]; }
void nrf_saadc_task_trigger(nrf_saadc_task_t task) {
    if (task == NRF_SAADC_TASK_START) {
        assert(!lpcomp && saadc.ENABLE == 1 && saadc.INTEN == 0 && saadc.CH[0].PSELP == NRF_SAADC_INPUT_AIN0 + LF_RSSI);
        assert(saadc.SAMPLERATE == (0x1000 | 158) && saadc.RESOLUTION == NRF_SAADC_RESOLUTION_14BIT);
        events[NRF_SAADC_EVENT_STARTED] = starts;
    } else if (task == NRF_SAADC_TASK_SAMPLE) {
        assert(mod && now_us - mod_since >= 300);
        end_at = now_us + dma_n * 158 / 16;
    } else {
        events[NRF_SAADC_EVENT_STOPPED] = true;
        end_at = 0;
    }
}

static void reader_callback(nrf_saadc_value_t *v, size_t n) { (void)v; (void)n; }

// The battery reading's registers come back, and nothing keeps the SAADC or LF_MOD
static const NRF_SAADC_Type battery = {1, 2, 3, 4, 5, {{6, 7, 8}}, 0};
static void before(void) { saadc = battery; lpcomp = true; }
static void after(void) {
    assert(saadc.INTENSET == battery.INTEN && saadc.INTEN == 0);
    saadc.INTENSET = 0;
    saadc.INTEN = battery.INTEN;
    assert(memcmp(&saadc, &battery, sizeof(saadc)) == 0);
    assert(!mod && !m_lf_adc_lent && !events[0] && !events[1] && !events[2]);
}

int main(void) {
    lf_carrier_result_t r, log[LF_CARRIER_LOG_N];
    bool differs;
    assert(lf_carrier_log(log) == 0);

    before();
    assert(lf_carrier_look(&r));
    after();
    assert(r.status == LF_CARRIER_OK && abs(r.ppm10 + 1086) < 20 && r.ripple > 400);

    before();
    assert(lf_carrier_check(-1086, &differs) && !differs);
    after();
    before();
    assert(lf_carrier_check(5000, &differs) && differs);
    after();

    // The checks aren't in the log. It keeps the last 8 looks, newest first.
    assert(lf_carrier_log(log) == 1 && memcmp(&log[0], &r, sizeof(r)) == 0);
    for (int i = 1; i <= 9; i++) {
        ppm = i * 100;
        before();
        assert(lf_carrier_look(&r));
        after();
    }
    assert(lf_carrier_log(log) == LF_CARRIER_LOG_N);
    for (int i = 0; i < LF_CARRIER_LOG_N; i++) {
        assert(abs(log[i].ppm10 - (9 - i) * 1000) < 20);
    }

    // The SAADC doesn't start, or a capture doesn't end
    starts = false;
    before();
    assert(!lf_carrier_look(&r));
    after();
    starts = true;
    ends = false;
    before();
    assert(!lf_carrier_check(0, &differs));
    after();
    ends = true;

    // Someone else has it: no register and no pin changes
    before();
    m_lf_adc_callback = reader_callback;
    const uint32_t t = now_us;
    assert(!lf_carrier_look(&r) && !lf_carrier_check(0, &differs) && !m_lf_adc_lent);
    m_lf_adc_callback = NULL;
    int16_t *a, *b;
    assert(lf_adc_borrow(&a, &b) && a != b && (uintptr_t)a % 4 == 0 && (uintptr_t)b % 4 == 0);
    assert(!lf_carrier_look(&r) && m_lf_adc_lent);
    lf_adc_return();
    assert(now_us == t && memcmp(&saadc, &battery, sizeof(saadc)) == 0);
    return 0;
}
"""


class TestLfCarrierLook(unittest.TestCase):
    def test_look(self):
        borrow = source_text("ble_main.c", "bool lf_adc_borrow(", "void lf_adc_return(")
        borrow += "\nvoid lf_adc_return(void) { m_lf_adc_lent = false; }\n"
        compile_and_run(
            TEST.replace("@BORROW@", borrow),
            sources=("lf_carrier_look.c", "utils/lf_carrier.c", "utils/line_fit.c"),
            cflags=("-fsanitize=address,undefined", "-fno-sanitize-recover=all"),
            headers=HEADERS,
        )


if __name__ == "__main__":
    unittest.main()
