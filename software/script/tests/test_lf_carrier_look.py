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
    "app_util_platform.h": "#pragma once\n#define APP_IRQ_PRIORITY_LOW 6\n",
    "bsp_delay.h": "#pragma once\n#include <stdint.h>\nvoid bsp_delay_us(uint32_t us);\n",
    "hw_connect.h": "#pragma once\n#define LF_MOD 7\n#define LF_RSSI 2\n",
    "nrf_gpio.h": r"""
#pragma once
#include <stdint.h>
void nrf_gpio_pin_set(uint32_t pin);
void nrf_gpio_pin_clear(uint32_t pin);
""",
    "nrfx_lpcomp.h": "#pragma once\nvoid nrfx_lpcomp_disable(void);\n",
    "nrf_timer.h": r"""
#pragma once
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#define NRF_TIMER1 1
#define NRF_TIMER_MODE_TIMER 0
#define NRF_TIMER_BIT_WIDTH_32 3
#define NRF_TIMER_FREQ_16MHz 0
typedef enum { NRF_TIMER_CC_CHANNEL0, NRF_TIMER_CC_CHANNEL1, NRF_TIMER_CC_CHANNEL2, NRF_TIMER_CC_CHANNEL3 } nrf_timer_cc_channel_t;
typedef enum { NRF_TIMER_TASK_START, NRF_TIMER_TASK_STOP, NRF_TIMER_TASK_CLEAR, NRF_TIMER_TASK_SHUTDOWN,
               NRF_TIMER_TASK_CAPTURE0 } nrf_timer_task_t;
typedef int nrf_timer_event_t;
#define nrf_timer_capture_task_get(channel) ((nrf_timer_task_t)(NRF_TIMER_TASK_CAPTURE0 + (channel)))
#define nrf_timer_compare_event_get(channel) ((nrf_timer_event_t)(channel))
#define nrf_timer_compare_int_get(channel) (1u << (channel))
#define TIMER1_IRQn 9
#define NRFX_IRQ_PRIORITY_SET(irq, priority) assert((irq) == TIMER1_IRQn && (priority) == 6)
#define NRFX_IRQ_ENABLE(irq) nvic(true)
#define NRFX_IRQ_DISABLE(irq) nvic(false)
#define NRFX_IRQ_PENDING_CLEAR(irq) ((void)(irq))
void nvic(bool on);
void nrf_timer_int_enable(int timer, uint32_t mask);
void nrf_timer_int_disable(int timer, uint32_t mask);
#define nrf_timer_task_address_get(timer, task) (0x100 + (task))
#define nrf_timer_event_address_get(timer, event) (0x200 + (event))
void nrf_timer_mode_set(int timer, int mode);
void nrf_timer_bit_width_set(int timer, int width);
void nrf_timer_frequency_set(int timer, int frequency);
void nrf_timer_task_trigger(int timer, nrf_timer_task_t task);
void nrf_timer_cc_write(int timer, nrf_timer_cc_channel_t channel, uint32_t value);
uint32_t nrf_timer_cc_read(int timer, nrf_timer_cc_channel_t channel);
void nrf_timer_event_clear(int timer, nrf_timer_event_t event);
bool nrf_timer_event_check(int timer, nrf_timer_event_t event);
""",
    "nrfx_ppi.h": r"""
#pragma once
#include <stdint.h>
typedef int nrfx_err_t;
typedef uint8_t nrf_ppi_channel_t;
#define NRFX_SUCCESS 0
nrfx_err_t nrfx_ppi_channel_alloc(nrf_ppi_channel_t *channel);
nrfx_err_t nrfx_ppi_channel_free(nrf_ppi_channel_t channel);
nrfx_err_t nrfx_ppi_channel_assign(nrf_ppi_channel_t channel, uint32_t event, uint32_t task);
nrfx_err_t nrfx_ppi_channel_enable(nrf_ppi_channel_t channel);
nrfx_err_t nrfx_ppi_channel_disable(nrf_ppi_channel_t channel);
""",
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
#define nrf_saadc_event_address_get(event) (0x300u + (event))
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
#include "nrf_timer.h"
#include "nrfx_lpcomp.h"
#include "nrfx_ppi.h"

NRF_SAADC_Type saadc;
#define ADC_BUF_COUNT 2
#define ADC_BUF_SIZE LF_ADC_BUF_SIZE
typedef void (*lf_adc_callback_t)(nrf_saadc_value_t *, size_t);
static nrf_saadc_value_t adc_buf[ADC_BUF_COUNT][ADC_BUF_SIZE] __attribute__((aligned(4)));
static lf_adc_callback_t m_lf_adc_callback;
static volatile bool m_lf_adc_lent;
@BORROW@

static bool driving;  // the PWM plays
static bool lpcomp, mod, events[3], starts = true, ends = true;
static uint32_t now_us, mod_since, end_at;
static int16_t *dma;
static uint32_t dma_n;
static double ppm = -108.6, amplitude = 300;

// TIMER1 at 16 MHz. It moves with bsp_delay_us(), and by 20 ticks for each access.
static bool counting, compared;
static uint64_t ticks;
static uint32_t base, cc[4];
static bool int_on, irq_on, woken;
static int wakes;
void TIMER1_IRQHandler(void);
void nvic(bool on) { irq_on = on; }
void nrf_timer_int_enable(int t, uint32_t mask) { assert(t == NRF_TIMER1 && mask == 1u << 3); int_on = true; }
void nrf_timer_int_disable(int t, uint32_t mask) { assert(t == NRF_TIMER1 && mask == 1u << 3); int_on = false; }
void lf_drive_phase_step(void) { assert(!woken); wakes++; }
static uint32_t late;  // an interrupt of this many ticks before the next write of the start
static struct { bool used, on; uint32_t event, task; } ppi[2];
static uint32_t free_channels = 2;
static uint64_t pwm_started;
#define PWM_TASK 0x4001C008u
static void pass(uint32_t n) {
    for (uint32_t i = 0; i < n; i++) {
        ticks++;
        if (counting && int_on && irq_on && (uint32_t)(ticks - base) == cc[3]) {
            woken = true;
            TIMER1_IRQHandler();
        }
        if (counting && (uint32_t)(ticks - base) == cc[0]) {
            compared = true;
            for (int c = 0; c < 2; c++) {
                if (ppi[c].on && ppi[c].event == 0x200) {
                    assert(ppi[c].task == PWM_TASK && pwm_started == 0);
                    pwm_started = ticks;
                }
            }
        }
    }
}
void nrf_timer_mode_set(int t, int mode) { assert(t == NRF_TIMER1 && mode == NRF_TIMER_MODE_TIMER && !counting); }
void nrf_timer_bit_width_set(int t, int width) { assert(t == NRF_TIMER1 && width == NRF_TIMER_BIT_WIDTH_32); }
void nrf_timer_frequency_set(int t, int f) { assert(t == NRF_TIMER1 && f == NRF_TIMER_FREQ_16MHz); }
void nrf_timer_task_trigger(int t, nrf_timer_task_t task) {
    assert(t == NRF_TIMER1);
    pass(20);
    if (task == NRF_TIMER_TASK_START) {
        counting = true;
    } else if (task == NRF_TIMER_TASK_STOP || task == NRF_TIMER_TASK_SHUTDOWN) {
        counting = false;
    } else if (task == NRF_TIMER_TASK_CLEAR) {
        base = (uint32_t)ticks;
    } else {
        cc[task - NRF_TIMER_TASK_CAPTURE0] = (uint32_t)ticks - base;
    }
}
void nrf_timer_cc_write(int t, nrf_timer_cc_channel_t channel, uint32_t value) {
    assert(t == NRF_TIMER1);
    if (ppi[1].on) {
        pass(late);
        late = 0;
    }
    cc[channel] = value;
}
uint32_t nrf_timer_cc_read(int t, nrf_timer_cc_channel_t channel) { assert(t == NRF_TIMER1); return cc[channel]; }
void nrf_timer_event_clear(int t, nrf_timer_event_t e) {
    assert(t == NRF_TIMER1 && (e == 0 || e == 3));
    *(e == 0 ? &compared : &woken) = false;
}
bool nrf_timer_event_check(int t, nrf_timer_event_t e) { assert(t == NRF_TIMER1 && e == 0); return compared; }
nrfx_err_t nrfx_ppi_channel_alloc(nrf_ppi_channel_t *channel) {
    for (uint8_t c = 0; c < free_channels; c++) {
        if (!ppi[c].used) {
            ppi[c].used = true;
            *channel = c;
            return NRFX_SUCCESS;
        }
    }
    return 4;
}
nrfx_err_t nrfx_ppi_channel_free(nrf_ppi_channel_t c) { ppi[c].used = false; return NRFX_SUCCESS; }
nrfx_err_t nrfx_ppi_channel_assign(nrf_ppi_channel_t c, uint32_t event, uint32_t task) {
    assert(ppi[c].used);
    ppi[c].event = event;
    ppi[c].task = task;
    return NRFX_SUCCESS;
}
nrfx_err_t nrfx_ppi_channel_enable(nrf_ppi_channel_t c) { ppi[c].on = true; return NRFX_SUCCESS; }
nrfx_err_t nrfx_ppi_channel_disable(nrf_ppi_channel_t c) { ppi[c].on = false; return NRFX_SUCCESS; }

#define DMA_LAG 40
static uint64_t carrier_start;  // the tick of the last capture's sample 0, where the carrier crests
void bsp_delay_us(uint32_t us) {
    assert(m_lf_adc_lent);  // the battery reading could interrupt here
    now_us += us;
    // The capture's last sample is DMA_LAG ticks before its END
    const bool ending = end_at != 0 && now_us >= end_at;
    const uint32_t over = ending ? (now_us - end_at) * 16 : 0;
    pass(us * 16 - over);
    if (ending && ends) {
        carrier_start = ticks - DMA_LAG - (uint64_t)(dma_n - 1) * 158;
        for (int c = 0; c < 2; c++) {
            if (ppi[c].on && ppi[c].event == 0x300 + NRF_SAADC_EVENT_END) {
                assert(ppi[c].task == 0x100 + NRF_TIMER_TASK_CAPTURE0 + 2);
                cc[2] = (uint32_t)ticks - base;
            }
        }
    }
    pass(over);
    if (end_at != 0 && now_us >= end_at) {
        // The first sample after the field came up is far too large
        for (uint32_t i = 0; i < dma_n; i++) {
            const double t = i * 158.0 / 16e6;
            dma[i] = i == 0 ? 9000 : (int16_t)lround(3000 + amplitude * cos(2 * M_PI * 125000 * (1 + ppm / 1e6) * t));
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
        assert(driving ? !mod : mod && now_us - mod_since >= 300);
        end_at = now_us + dma_n * 158 / 16;
    } else {
        events[NRF_SAADC_EVENT_STOPPED] = true;
        // The SDK's driver says that STOP can raise END again
        for (int c = 0; c < 2; c++) {
            if (ppi[c].on && ppi[c].event == 0x300 + NRF_SAADC_EVENT_END) {
                cc[2] = (uint32_t)ticks - base + 50;
            }
        }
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
    // No PPI channel to spare: a burst can't be lined up. Nothing stays allocated or running.
    for (free_channels = 0; free_channels < 2; free_channels++) {
        before();
        assert(!lf_carrier_find_crest(0) && !counting && !ppi[0].used && !m_lf_adc_lent);
        assert(memcmp(&saadc, &battery, sizeof(saadc)) == 0);
    }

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

    // A burst starts where the policy asks, wherever the capture fell, and an interrupt only makes it start later
    for (int i = 0; i < 300; i++) {
        ppm = i % 3 ? -108.6 : 2068;
        pass((uint32_t)i * 37);
        before();
        assert(lf_carrier_find_crest((int32_t)lround(ppm * 10)) && counting);
        after();
        assert(!ppi[0].on && !ppi[1].on);
        pass((uint32_t)rand() % 5000);
        const uint8_t offset = (uint8_t)(i * 5);
        const uint64_t asked = ticks;
        late = i % 5 ? 0 : (uint32_t)rand() % 3000;
        pwm_started = 0;
        // A burst that ends `drift` ticks late starts half of that early
        const double period = 128 / (1 + ppm / 1e6);
        const int drift = i % 5 - 2;
        lf_carrier_start_burst(PWM_TASK, offset, (uint32_t)lround(7000 * period) + drift, 9);
        assert(pwm_started >= asked && pwm_started - asked < (i % 5 ? 1500 : 5000));
        assert(!counting && !ppi[0].on && !ppi[1].on);
        const double off = (lround(7000 * period) + drift - 7000 * period) * 9;
        const double turns = ((double)(pwm_started - carrier_start - DMA_LAG) - offset + off / 2) / period;
        assert(fabs(turns - round(turns)) * period < 4);
    }
    // A loop: the timer counts on, wakes lf_drive_phase.c once at each count that it asks for, and lines up its samples
    before();
    assert(lf_carrier_find_crest((int32_t)lround(ppm * 10)));
    after();
    pwm_started = 0;
    lf_carrier_start_loop(PWM_TASK, 0, 7000 * 128, 4);
    assert(counting && !ppi[0].on && !ppi[1].on && pwm_started == (uint64_t)base + lf_carrier_loop_start());
    driving = true;
    lpcomp = false;
    const uint32_t from = lf_carrier_loop_start();
    for (int i = 1; i <= 5; i++) {
        lf_carrier_wake_at(from + i * 100000u);
        while (lf_carrier_count() < from + i * 100000u - 100) assert(wakes == i - 1);
        while (lf_carrier_count() < from + i * 100000u + 100) {}
        assert(wakes == i);
        int16_t x[42];
        uint32_t last = 0;
        saadc = battery;
        const uint32_t start = lf_carrier_count();
        assert(lf_carrier_sample_start(42) && !lpcomp);
        bsp_delay_us(42 * 10);
        if (i == 5) {  // a stop takes the samples back too
            lf_carrier_wake_stop();
            after();
            assert(!ppi[0].on && !lf_carrier_sample_end(x, 42, &last));
            break;
        }
        assert(lf_carrier_sample_end(x, 42, &last));
        after();
        assert(last - start >= 41 * 158 && last - start < 41 * 158 + 400 && !ppi[0].on && x[1] != x[2]);
    }
    m_lf_adc_callback = reader_callback;
    assert(!lf_carrier_sample_start(42));
    m_lf_adc_callback = NULL;
    pass(5000);
    assert(wakes == 5 && !counting && !int_on && !irq_on);
    driving = false;

    // No capture, or no carrier: the timer stops
    ends = false;
    before();
    assert(!lf_carrier_find_crest(0) && !counting && !ppi[0].on);
    after();
    ends = true;
    amplitude = 10;
    before();
    assert(!lf_carrier_find_crest(0) && !counting && !ppi[0].on);
    after();
    amplitude = 300;

    // Someone else has it: no register and no pin changes
    before();
    m_lf_adc_callback = reader_callback;
    const uint32_t t = now_us;
    assert(!lf_carrier_look(&r) && !lf_carrier_check(0, &differs) && !lf_carrier_find_crest(0));
    assert(!m_lf_adc_lent);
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
