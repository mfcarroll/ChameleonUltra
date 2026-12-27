#!/usr/bin/env python3
"""
Host test for the field watch in lf_tag_em.c, with the real trim policy.

It runs the player's own code against a model of the PWM, the SAADC, LPCOMP and the app timer. A scripted reader turns its
field off for a while, and the test checks when the card stops and how it starts again.
"""

import unittest

from lf_host import compile_and_run
from test_lf_commands import source_text

PLAYER_FILE = "rfid/nfctag/lf/lf_tag_em.c"

HEADERS = {
    "fds_util.h": r"""
#pragma once
#include <stdbool.h>
#include <stdint.h>
bool fds_read_sync(uint16_t id, uint16_t key, uint16_t *length, uint8_t *buffer);
bool fds_write_sync(uint16_t id, uint16_t key, uint16_t length, void *buffer);
""",
    "tag_emulation.h": "#pragma once\n#define TAG_MAX_SLOT_NUM 8\n",
}

# Everything the player uses. Times are in us. Interrupts run one after another, because all of them have the same
# priority. A handler's delays move the time, and the interrupts of that time run once the handler returns.
MODEL = r"""
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fds_util.h"
#include "lf_carrier_look.h"
#include "lf_drive_phase.h"
#include "lf_emu_options.h"
#include "lf_emu_trim.h"
#include "nrf_log.h"
#include "nrf_pwm.h"
#include "protocols/protocols.h"

#define SLOT 7
bool fds_read_sync(uint16_t id, uint16_t key, uint16_t *length, uint8_t *buffer) {
    (void)id; (void)key; (void)length; (void)buffer;
    return false;
}
bool fds_write_sync(uint16_t id, uint16_t key, uint16_t length, void *buffer) {
    (void)id; (void)key; (void)length; (void)buffer;
    return true;
}

static int64_t now;

// The reader. Level i holds from at[i] to at[i + 1], and changes the field number if the field goes.
#define MAX_STEPS 64
static struct { int64_t at; int level; int32_t ppm10; } steps[MAX_STEPS];
static int step_count;
static int64_t pulse_every, pulse_on;  // not 0: a reader that pulses its field from 1 ms on, instead of the steps
static int32_t carrier_at(int64_t t) {
    int32_t ppm10 = 0;
    for (int i = 0; i < step_count && steps[i].at <= t; i++) ppm10 = steps[i].ppm10;
    return ppm10;
}
static int32_t playing_ppm10;  // the trim in the waveform
static int level_at(int64_t t) {
    int level = 0;
    if (pulse_every > 0) return t >= 1000 && (t - 1000) % pulse_every < pulse_on ? 12000 : 0;
    for (int i = 0; i < step_count && steps[i].at <= t; i++) level = steps[i].level;
    return level;
}
static int field_number(int64_t t) {
    int n = 0;
    if (pulse_every > 0) return t < 1000 ? 0 : (int)((t - 1000) / pulse_every) + 1;
    for (int i = 0; i < step_count && steps[i].at <= t; i++) {
        if (steps[i].level > 0 && (i == 0 || steps[i - 1].level == 0)) n++;
    }
    return n;
}

// What happened
typedef struct { int64_t at; char what; int field; } note_t;
#define MAX_NOTES 100000
static note_t notes[MAX_NOTES];
static int note_count;
static void note(char what, int field) {
    assert(note_count < MAX_NOTES);
    notes[note_count++] = (note_t) {now, what, field};
}

// The PWM
typedef struct { int *p_registers; } nrfx_pwm_t;
typedef enum { NRFX_PWM_EVT_STOPPED, NRFX_PWM_EVT_FINISHED } nrfx_pwm_evt_type_t;
#define NRFX_PWM_FLAG_STOP 1
#define NRFX_PWM_FLAG_LOOP 2
#define NRFX_PWM_FLAG_NO_EVT_FINISHED 4
#define NRFX_PWM_FLAG_START_VIA_TASK 8
#define NRF_PWM_SHORT_LOOPSDONE_STOP_MASK 1
static const nrfx_pwm_t m_broadcast;
static nrf_pwm_sequence_t sequence = {.length = 8}, parts[2];
static const nrf_pwm_sequence_t *m_pwm_seq = &sequence;
static int64_t frame_us = 16384;
static bool pwm_on;
static int64_t pwm_start, pwm_stop, loop_us;  // pwm_stop: 0 while it loops

// The pins. A card that drives the antenna leaves its own signal on LF_RSSI, unless LF_MOD's load empties the detector.
#define LF_MOD 11
#define LF_ANT_DRIVER 12
#define NRF_PWM_CHANNEL_COUNT 4
#define NRF_PWM_PIN_NOT_CONNECTED 0xFFFFFFFF
static bool phase_looks;  // lf_drive_phase.c samples the field in the frames that play
static uint32_t pwm_pin = LF_MOD, second_pin = NRF_PWM_PIN_NOT_CONNECTED;
// Two periods, one of each polarity. A new render sets channel_1 to 0.
static nrf_pwm_values_wave_form_t wave[2] = {{.channel_0 = 512, .counter_top = 1024}, {.channel_0 = 0x8000 | 640, .counter_top = 1280}};
nrf_pwm_values_wave_form_t *lf_wave_buffer(void) { return wave; }
static bool pin_level[16], pwm_enabled = true;
static int64_t mod_since, own_signal_until, charged_at;
static void nrf_gpio_pin_set(int pin) {
    assert(!pwm_on && pin == LF_MOD);
    if (!pin_level[pin]) mod_since = now;
    pin_level[pin] = true;
}
static void nrf_gpio_pin_clear(int pin) {
    assert(!pwm_on);
    if (pin == LF_MOD && pin_level[pin] && now - mod_since >= 450) {
        own_signal_until = 0;
        charged_at = now + 150;
    }
    pin_level[pin] = false;
}
static void nrf_gpio_cfg_output(int pin) { (void)pin; }
static void nrf_pwm_disable(int *registers) { (void)registers; assert(!pwm_on); pwm_enabled = false; }
static void nrf_pwm_enable(int *registers) { (void)registers; pwm_enabled = true; }
static void nrf_pwm_pins_set(int *registers, uint32_t pins[NRF_PWM_CHANNEL_COUNT]) {
    (void)registers;
    assert(!pwm_enabled && !pin_level[LF_MOD] && !pin_level[LF_ANT_DRIVER]);
    assert(pins[1] == NRF_PWM_PIN_NOT_CONNECTED || (pins[0] == LF_ANT_DRIVER && pins[1] == LF_MOD));
    second_pin = pins[1];
    pwm_pin = pins[0];
}
const nrf_pwm_sequence_t *lf_wave_body(void) { return &parts[0]; }
const nrf_pwm_sequence_t *lf_wave_last_entry(void) { return &parts[1]; }
static uint32_t playback(uint16_t frames, uint32_t flags) {
    assert(!pwm_on);
    pwm_on = true;
    pwm_start = now;
    loop_us = frames * frame_us;
    const bool loops = flags & NRFX_PWM_FLAG_LOOP;
    // A driven loop has LF_MOD on while the driver's pin is low, from its start to its end
    assert(second_pin == (loops && pwm_pin == LF_ANT_DRIVER ? LF_MOD : NRF_PWM_PIN_NOT_CONNECTED));
    for (int i = 0; second_pin == LF_MOD && i < 2; i++) assert(wave[i].channel_1 == (wave[i].channel_0 ^ 0x8000));
    assert(loops != !!(flags & NRFX_PWM_FLAG_STOP));
    pwm_stop = loops ? 0 : now + loop_us;
    assert(pwm_enabled && (pwm_pin == LF_MOD || pwm_pin == LF_ANT_DRIVER));
    // Upper case letters for a card that modulates the load
    note(pwm_pin == LF_MOD ? (loops ? 'L' : 'B') : (loops ? 'l' : 'b'), field_number(now));
    return 1;
}
static uint32_t nrfx_pwm_simple_playback(const nrfx_pwm_t *p, const nrf_pwm_sequence_t *s, uint16_t n, uint32_t flags) {
    assert(p == &m_broadcast && s == &sequence && s->repeats == 0);
    return playback(n, flags);
}
static uint32_t nrfx_pwm_complex_playback(const nrfx_pwm_t *p, const nrf_pwm_sequence_t *a, const nrf_pwm_sequence_t *b,
                                          uint16_t n, uint32_t flags) {
    assert(p == &m_broadcast && a == &parts[0] && b == &parts[1] && sequence.repeats > 0);
    return playback(n, flags);
}
static bool nrfx_pwm_stop(const nrfx_pwm_t *p, bool wait) {
    assert(p == &m_broadcast);
    if (wait) {
        if (pwm_on && pwm_pin == LF_ANT_DRIVER) own_signal_until = now + 15000;
        pwm_on = false;
        pwm_stop = 0;
        return true;
    }
    assert(pwm_on);
    note('s', field_number(now));
    if (pwm_stop == 0 || pwm_stop > now + 16) pwm_stop = now + 16;
    return false;
}
static void nrf_pwm_shorts_set(int *registers, uint32_t shorts) {
    assert(registers == m_broadcast.p_registers && shorts == NRF_PWM_SHORT_LOOPSDONE_STOP_MASK && pwm_on && pwm_stop == 0);
    note('e', field_number(now));
    pwm_stop = pwm_start + ((now - pwm_start) / loop_us + 1) * loop_us;
}

// LPCOMP
typedef enum { NRF_LPCOMP_EVENT_UP, NRF_LPCOMP_EVENT_DOWN } nrf_lpcomp_event_t;
#define NRF_LPCOMP_TASK_SAMPLE 1
#define LPCOMP_INTENSET_UP_Msk 1
static struct { uint32_t INTENSET; } lpcomp_registers;
#define NRF_LPCOMP (&lpcomp_registers)
static bool lpcomp_on = true;
static void nrfx_lpcomp_enable(void) { lpcomp_on = true; }
static void nrfx_lpcomp_disable(void) { lpcomp_on = false; }
static void nrf_lpcomp_task_trigger(int task) { (void)task; }
static int nrf_lpcomp_result_get(void) {
    assert(lpcomp_on);
    return (level_at(now) >= 300 && now >= charged_at) || pwm_on || now < own_signal_until;
}

// The SAADC. A sample is 200 without a field.
typedef int16_t nrf_saadc_value_t;
static struct {
    uint32_t ENABLE, INTEN, RESOLUTION, OVERSAMPLE, SAMPLERATE, INTENSET;
    struct { uint32_t PSELP, PSELN, CONFIG; } CH[1];
} saadc = {.ENABLE = 1, .INTEN = 0x3F, .RESOLUTION = 2, .CH[0] = {5, 0, 77}};
#define NRF_SAADC (&saadc)
#define LF_RSSI 2
typedef uint32_t nrf_saadc_input_t;
typedef struct { uint32_t pin_p, acq_time; } nrf_saadc_channel_config_t;
typedef enum { NRF_SAADC_EVENT_STARTED, NRF_SAADC_EVENT_END, NRF_SAADC_EVENT_STOPPED } nrf_saadc_event_t;
typedef enum { NRF_SAADC_TASK_START, NRF_SAADC_TASK_SAMPLE, NRF_SAADC_TASK_STOP } nrf_saadc_task_t;
#define NRF_SAADC_INPUT_AIN0 1
#define NRF_SAADC_INT_ALL 0xFFFFFFFFu
#define NRF_SAADC_RESOLUTION_14BIT 3
#define NRF_SAADC_OVERSAMPLE_DISABLED 0
#define NRF_SAADC_ACQTIME_5US 1
#define NRFX_SAADC_DEFAULT_CHANNEL_CONFIG_SE(pin) {.pin_p = (pin)}
static bool lent, measuring, meter_ready = true;
static nrf_saadc_value_t adc_buf[2][2048], *window;
static uint32_t window_n;
static int64_t window_at = -1;  // -1: no capture runs
static int windows, borrows, adc_events;
static int noise_floor;        // not 0: each window has a level of its own, from this one to twice this
static int noise;
static bool adc_taken;          // something else has the SAADC, so lf_adc_borrow() fails
static bool lf_adc_borrow(nrf_saadc_value_t **a, nrf_saadc_value_t **b) {
    if (adc_taken) return false;
    assert(!lent && !measuring);
    lent = true;
    borrows++;
    *a = adc_buf[0];
    *b = adc_buf[1];
    return true;
}
static void lf_adc_return(void) {
    assert(lent && window_at < 0);
    // The battery reading's settings are back. It may have set them up since the watch took the SAADC.
    assert(!meter_ready || (saadc.INTENSET == 0x3F && saadc.ENABLE == 1 && saadc.RESOLUTION == 2 &&
                            saadc.CH[0].PSELP == 5 && saadc.CH[0].CONFIG == 77 && saadc.SAMPLERATE == 0));
    saadc.INTEN = saadc.INTENSET;
    lent = false;
}
static void nrf_saadc_int_disable(uint32_t mask) { saadc.INTEN &= ~mask; }
static void nrf_saadc_disable(void) { saadc.ENABLE = 0; }
static void nrf_saadc_enable(void) { saadc.ENABLE = 1; }
static void nrf_saadc_resolution_set(uint32_t r) { saadc.RESOLUTION = r; }
static void nrf_saadc_oversample_set(uint32_t o) { saadc.OVERSAMPLE = o; }
static void nrf_saadc_continuous_mode_enable(uint32_t cc) { assert(cc == 320); saadc.SAMPLERATE = 0x1000 | cc; }
static void nrf_saadc_continuous_mode_disable(void) { saadc.SAMPLERATE = 0; }
static void nrf_saadc_channel_init(uint8_t channel, const nrf_saadc_channel_config_t *c) {
    saadc.CH[channel].PSELP = c->pin_p;
    saadc.CH[channel].PSELN = 0;
    saadc.CH[channel].CONFIG = c->acq_time << 16;
}
static void nrf_saadc_buffer_init(nrf_saadc_value_t *b, uint32_t n) {
    assert(b == adc_buf[0]);
    window = b;
    window_n = n;
}
static void nrf_saadc_event_clear(nrf_saadc_event_t e) { (void)e; }
static bool nrf_saadc_event_check(nrf_saadc_event_t e) {
    if (e != NRF_SAADC_EVENT_END) return true;
    if (window_at < 0 || now < window_at + (int64_t)window_n * 20) return false;
    for (uint32_t i = 0; i < window_n; i++) {
        int level = level_at(window_at + i * 20);
        if (level > 0 && noise_floor > 0) level = noise;
        window[i] = level == 0 ? 200 : (int16_t)(i % 2 ? level : level / 4);
    }
    return true;
}
static void nrf_saadc_task_trigger(nrf_saadc_task_t t) {
    // A look and the watch never use the SAADC at the same time
    assert(lent && !measuring);
    if (t == NRF_SAADC_TASK_SAMPLE) {
        assert(saadc.ENABLE && saadc.INTEN == 0);
        window_at = now;
        noise = noise_floor + (noise_floor > 0 ? rand() % noise_floor : 0);
        windows++;
    } else if (t == NRF_SAADC_TASK_STOP) {
        window_at = -1;
    }
}

// The app timer. A repeated timer keeps its rhythm, so late ticks come one after another.
typedef struct { void (*handler)(void *); int64_t next, period; bool on, marked; } app_timer_t;
#define APP_TIMER_DEF(name) static app_timer_t name##_data, *const name = &name##_data
#define APP_TIMER_MODE_REPEATED 1
#define APP_TIMER_MODE_SINGLE_SHOT 2
#define APP_TIMER_TICKS(ms) ((ms) * 1000)
#define APP_ERROR_CHECK(x) assert((x) == 0)
#define NRF_SUCCESS 0
static bool timer_queue_full;
static app_timer_t *timer, *quiet;  // the watch's, and the single-shot one
static int app_timer_create(app_timer_t *const *t, int mode, void (*handler)(void *)) {
    *(mode == APP_TIMER_MODE_REPEATED ? &timer : &quiet) = *t;
    (*t)->handler = handler;
    return 0;
}
static int app_timer_start(app_timer_t *t, uint32_t us, void *ctx) {
    (void)ctx;
    assert(t == timer || t == quiet);
    if (timer_queue_full) {
        t->marked = true;  // app_timer2 marks the timer as running before it finds the queue full
        return 4;
    }
    if (t->marked) return 0;
    if (!t->on) {
        t->on = true;
        t->period = us;
        t->next = now + us;
    }
    return 0;
}
static bool irqs_masked[2], stop_needs_mask;
static int app_timer_stop(app_timer_t *t) {
    assert(t != timer || !stop_needs_mask || (irqs_masked[0] && irqs_masked[1]));
    t->on = t->marked = false;
    return 0;
}

// lf_sense_disable()
#define LPCOMP_IRQn 0
#define nrfx_get_irq_number(registers) 1
#define NRFX_IRQ_DISABLE(irq) irqs_masked[irq] = true
#define NRFX_IRQ_ENABLE(irq) irqs_masked[irq] = false
static void nrfx_pwm_uninit(const nrfx_pwm_t *p) {
    nrfx_pwm_stop(p, true);
    pwm_enabled = false;
}
static void pwm_init(void) {
    irqs_masked[1] = false;
    pwm_enabled = true;
    pwm_pin = LF_MOD;
    second_pin = NRF_PWM_PIN_NOT_CONNECTED;
}
static void nrfx_lpcomp_uninit(void) { lpcomp_on = false; }
static bool up_cleared, pending_cleared;
static void nrf_lpcomp_event_clear(int event) { up_cleared = irqs_masked[0] && event == NRF_LPCOMP_EVENT_UP; }
#define NRFX_IRQ_PENDING_CLEAR(irq) pending_cleared = irqs_masked[irq]
static void hfclk_release(void) {}

// The rest of the unit
#define RGB_BLUE 0
#define SLEEP_DELAY_MS_FIELD_125KHZ_LOST 4000
#define TAG_FIELD_LED_ON()
#define TAG_FIELD_LED_OFF()
#define ANT_NO_MOD() nrf_gpio_pin_clear(LF_MOD)
static volatile bool m_is_lf_emulating, g_is_tag_emulating;
static bool g_usb_led_marquee_enable;
static void sleep_timer_stop(void) {}
static void sleep_timer_start(int ms) { (void)ms; note('x', field_number(now)); }
static void set_slot_light_color(int color) { (void)color; }
static void bsp_delay_us(int us) { now += us; }
static void bsp_delay_ms(int ms) { now += ms * 1000; }

// The measurements. A look fits the carrier that is there. A crest belongs to the field it was taken in.
static void measure(int64_t us) {
    assert(!pwm_on && !lent && !measuring && !phase_looks && second_pin == NRF_PWM_PIN_NOT_CONNECTED);
    measuring = true;
    now += us;
    measuring = false;
}
static int refused_looks;  // the next looks give no answer
static int32_t first_look_high;  // what a look in the first 20 ms of a field reads too much, in 0.1 ppm
static int64_t field_since(int64_t t) {
    int64_t since = 0;
    for (int i = 0; i < step_count && steps[i].at <= t; i++) {
        if (steps[i].level > 0 && (i == 0 || steps[i - 1].level == 0)) since = steps[i].at;
    }
    return since;
}
bool lf_carrier_look(lf_carrier_result_t *r) {
    const int from = field_number(now);
    if (adc_taken) return false;
    measure(8400);
    const bool ok = from == field_number(now) && level_at(now) > 0 && refused_looks == 0;
    refused_looks -= refused_looks > 0;
    *r = (lf_carrier_result_t) {.ppm10 = carrier_at(now) + (now - field_since(now) < 20000 ? first_look_high : 0), .ripple = ok ? 2000 : 10, .status = ok ? LF_CARRIER_OK : LF_CARRIER_WEAK};
    note('m', field_number(now));
    return true;
}
bool lf_carrier_check(int32_t learned_ppm10, bool *differs) {
    if (adc_taken) return false;
    measure(1600);
    *differs = abs(learned_ppm10 - carrier_at(now)) > 750;
    note('c', field_number(now));
    return true;
}
static int crest_field;
bool lf_carrier_find_crest(int32_t ppm10) {
    (void)ppm10;
    if (adc_taken) return false;
    measure(1000);
    crest_field = level_at(now) > 0 ? field_number(now) : 0;
    return crest_field > 0;
}
void lf_carrier_start_burst(uint32_t task, uint8_t offset, uint32_t frame_ticks, uint16_t frames) {
    (void)offset; (void)frame_ticks; (void)frames;
    assert(task == 1 && pwm_on);
    note('P', crest_field);  // this burst is aligned with this field's carrier
}
void lf_carrier_start_loop(uint32_t task, uint8_t offset, uint32_t frame_ticks, uint16_t frames) {
    lf_carrier_start_burst(task, offset, frame_ticks, frames);
}
void lf_drive_phase_begin(uint16_t entries, uint32_t frame_ticks, int32_t ppm10) {
    (void)frame_ticks;
    lf_emu_trim_status_t s;
    lf_emu_trim_status(&s);
    assert(pwm_on && !phase_looks && second_pin == LF_MOD && entries == 2 && ppm10 == s.trim_ppm10);
    phase_looks = true;
}
void lf_drive_phase_end(void) { phase_looks = false; }
"""

RUN = r"""
static void render_trim(const lf_emu_plan_t *plan) {
    assert(!pwm_on);
    playing_ppm10 = plan->trim_ppm10;
    wave[0].channel_1 = wave[1].channel_1 = 0;
    now += 2900;
}

// Runs the interrupts up to `until`
static void run(int64_t until) {
    for (;;) {
        int64_t next = until;
        int what = 0;
        if (pwm_on && pwm_stop > 0 && pwm_stop < next) next = pwm_stop, what = 1;
        if (timer->on && timer->next < next) next = timer->next, what = 2;
        if (quiet->on && quiet->next < next) next = quiet->next, what = 4;
        if (lpcomp_on && !m_is_lf_emulating && pulse_every > 0) {
            const int64_t at = now < 1000 ? 1000 : level_at(now) > 0 ? now : 1000 + (now - 1000 + pulse_every) / pulse_every * pulse_every;
            if (at < next) next = at, what = 3;
        } else if (lpcomp_on && !m_is_lf_emulating) {
            for (int i = 0; i < step_count; i++) {
                const int64_t at = steps[i].at > now ? steps[i].at : now;
                if (level_at(at) >= 300 && at < next) next = at, what = 3;
            }
        }
        if (next > now) now = next;
        if (what == 0) return;
        if (what == 1) {
            pwm_on = false;
            pwm_stop = 0;
            note('.', field_number(now));
            if (pwm_pin == LF_ANT_DRIVER) own_signal_until = now + 15000;
            pwm_handler(NRFX_PWM_EVT_STOPPED);
        } else if (what == 2) {
            timer->next += timer->period;
            timer->handler(NULL);
        } else if (what == 4) {
            quiet->on = false;
            note('q', field_number(now));
            quiet->handler(NULL);
        } else {
            lpcomp_event_handler(NRF_LPCOMP_EVENT_UP);
        }
    }
}

static void begin(void) {
    now = 0;
    note_count = step_count = 0;
    pulse_every = 0;
    windows = borrows = 0;
    pwm_on = m_is_lf_emulating = false;
    pwm_stop = 0;
    pwm_enabled = true;
    window_at = -1;
    lpcomp_on = true;
    lent = adc_taken = timer_queue_full = false;
    noise_floor = refused_looks = first_look_high = 0;
    own_signal_until = charged_at = 0;
    pin_level[LF_MOD] = pin_level[LF_ANT_DRIVER] = m_driven = false;
    pwm_pin = LF_MOD;
    second_pin = NRF_PWM_PIN_NOT_CONNECTED;
    phase_looks = false;
    saadc.INTEN = saadc.INTENSET = 0x3F;
    saadc.ENABLE = 1;
    saadc.RESOLUTION = 2;
    saadc.SAMPLERATE = 0;
    saadc.CH[0].PSELP = 5;
    saadc.CH[0].PSELN = 0;
    saadc.CH[0].CONFIG = 77;
    memset(&m_watch, 0, sizeof(m_watch));
    if (timer != NULL) timer->on = quiet->on = false;
    watch_init();
}
static void reader_at(int64_t at_us, int level, int32_t ppm10) {
    assert(step_count < MAX_STEPS);
    steps[step_count].at = at_us;
    steps[step_count].ppm10 = ppm10;
    steps[step_count++].level = level;
}
static void reader(int64_t at_us, int level) { reader_at(at_us, level, -1086); }
"""

TEST = r"""
static void load(uint8_t mode, uint8_t modulation, int64_t us, uint32_t repeats) {
    static lf_modulation_t mod;
    lf_emu_plan_t plan;
    mod = (lf_modulation_t) {.modulation = modulation, .bit_cycles = 50, .frame_bits = 96};  // for turns: 38.4 ms
    frame_us = us;
    sequence.repeats = repeats;
    m_frames_per_burst = (uint16_t)((500000 + us - 1) / us);
    if (m_frames_per_burst < 2) m_frames_per_burst = 2;
    assert(lf_emu_options_set(SLOT, (lf_emu_slot_options_t) {mode, 0, 0}));
    assert(lf_emu_trim_on_load(SLOT, 0, &mod, &plan) == (mode >= LF_EMU_MODE_TRIM));
    playing_ppm10 = mode >= LF_EMU_MODE_TRIM ? plan.trim_ppm10 : 0;
}
static void late_start(void) {
    // A T5577's start, in stock and with a known reader
    static const uint8_t modes[] = {LF_EMU_MODE_STOCK, LF_EMU_MODE_TRIM, LF_EMU_MODE_DRIVE};
    static lf_modulation_t mod = {.modulation = LF_MODULATION_FSK};
    lf_emu_plan_t plan;
    load(LF_EMU_MODE_STOCK, LF_MODULATION_FSK, 38400, 0);
    for (int i = 0; i < 3; i++) {
        assert(lf_emu_options_set(SLOT, (lf_emu_slot_options_t) {modes[i], LF_EMU_LEARNED_VALID | LF_EMU_LATE_START, -109}));
        lf_emu_trim_on_load(SLOT, 0, &mod, &plan);
        begin();
        reader(1000, 12000);
        reader(100000, 0);
        run(3000000);
        int64_t start = INT64_MAX;
        for (int k = 0; k < note_count && start == INT64_MAX; k++) {
            if (strchr("BLl", notes[k].what) != NULL) start = notes[k].at;
        }
        // The drive takes a look first, which is longer than the wait
        assert(start - 1000 >= 2100 && start - 1000 <= (modes[i] == LF_EMU_MODE_DRIVE ? 12500 : 2700));
    }
}
static int count(char what, int64_t from, int64_t to) {
    int n = 0;
    for (int i = 0; i < note_count; i++) n += notes[i].what == what && notes[i].at >= from && notes[i].at < to;
    return n;
}
static int64_t first(char what, int64_t from) {
    for (int i = 0; i < note_count; i++) {
        if (notes[i].what == what && notes[i].at >= from) return notes[i].at;
    }
    return INT64_MAX;
}
// When a burst first plays in time with field `field`
static int64_t aligned(int field) {
    for (int i = 0; i < note_count; i++) {
        if (notes[i].what == 'P' && notes[i].field == field) return notes[i].at;
    }
    return INT64_MAX;
}

// A PSK card in a field that goes for `gap` at `off`. Reports how the card took it.
static void psk_gap(int64_t gap, int *caught, int64_t *stop_after, int64_t *back_after) {
    *caught = 0;
    *stop_after = *back_after = 0;
    int runs = 0;
    for (uint32_t repeats = 0; repeats < 2; repeats++) {
        for (int64_t off = 150000; off < 170000; off += 97) {
            load(LF_EMU_MODE_TRIM, LF_MODULATION_PSK, 16384, repeats);
            begin();
            const int64_t back = off + gap;
            reader(1000, 12000);
            reader(off, 0);
            reader(back, 12000);
            reader(3000000, 0);
            run(4000000);
            runs++;
            assert(aligned(1) < 16000);
            const int64_t stop = first('s', off);
            assert(count('s', 0, off) == 0);
            if (stop < back + 6000) {
                (*caught)++;
                if (stop - off > *stop_after) *stop_after = stop - off;
                if (aligned(2) - back > *back_after) *back_after = aligned(2) - back;
            } else {
                // Not noticed. The next burst starts at a crest of the new carrier all the same.
                assert(aligned(2) < 540000);
            }
            // The card plays on to the reader's end, and the watch never gave up
            assert(count('P', 2400000, 3000000) >= 1 && m_watch.on == false && !m_is_lf_emulating);
            // It notices the end of the field much sooner than after a burst
            assert(first('x', 3000000) < 3013000);
            assert(!lent && windows > 500);
        }
    }
    printf("PSK gap %.1f ms: caught %d of %d, stops within %.1f ms, plays in time %.1f ms after the field is back\n",
           gap / 1000.0, *caught, runs, *stop_after / 1000.0, *back_after / 1000.0);
    *caught = *caught * 1000 / runs;
}

// Stops within a frame while the reader's field is on
static int cut_frames(void) {
    int64_t start = 0;
    int cut = 0;
    for (int i = 0; i < note_count; i++) {
        if (strchr("BLbl", notes[i].what) != NULL) start = notes[i].at;
        if (notes[i].what == '.') cut += (notes[i].at - start) % frame_us != 0 && level_at(notes[i].at) > 0;
    }
    return cut;
}

static void fsk(void) {
    // An FSK card plays without a pause. Its looks come after 0.5 s until the reader is known, at the end of a frame.
    load(LF_EMU_MODE_TRIM, LF_MODULATION_FSK, 38400, 0);
    begin();
    reader(1000, 12000);
    reader(9000000, 0);
    run(10000000);
    assert(count('L', 0, 10000000) == 3 && count('B', 0, 10000000) == 0);  // the start, a look, the check after 5 s
    assert(count('m', 0, 10000000) == 2 && count('e', 0, 9000000) == 2 && count('s', 0, 10000000) == 0);
    const int64_t start = first('L', 0), look = first('m', 20000);
    assert(first('e', 0) - start == 500000 && look - start < 500000 + 2 * 38400 + 12000);
    // The watch sees the end of the field within 153 ms, and the card then finishes its two frames
    assert(count('e', 9000000, 10000000) == 1 && first('x', 9000000) < 9000000 + 155000 + 2 * 38400);

    // The same reader again: the short check is enough at the start, and one look confirms it
    for (int64_t gap = 1000; gap <= 200000; gap = gap * 5 / 4 + 100) {
        for (int64_t off = 0; off < 50000; off += 1300) {
            begin();
            const int64_t back = 200000 + off + gap;
            reader(1000, 12000);
            reader(200000 + off, 0);
            reader(back, 12000);
            reader(2000000, 0);
            run(3000000);
            assert(count('m', 0, 3000000) == 1 && count('s', 0, 3000000) == 0);
            const int plays = count('L', 0, 3000000) - 1;
            // One stop for the look, one at the end, and one more if the watch saw the gap
            assert(count('e', 0, 3000000) == plays + 1 && cut_frames() == 0);
            assert(plays == 1 || (plays == 2 && first('e', 0) - (200000 + off) <= 153000));
            // Two windows in a row have to fall in the gap
            assert(gap > 52000 || plays == 1);
            assert(gap < 103000 || plays == 2);
        }
    }
}

// How much of [from, to) the card plays without a break, at the most
static int64_t longest_play(int64_t from, int64_t to) {
    int64_t longest = 0, start = -1;
    for (int i = 0; i < note_count; i++) {
        if (strchr("LBlb", notes[i].what) != NULL) start = notes[i].at;
        if (notes[i].what == '.' || i == note_count - 1) {
            const int64_t end = notes[i].what == '.' ? notes[i].at : now;
            const int64_t a = start > from ? start : from, b = end < to ? end : to;
            if (start >= 0 && b - a > longest) longest = b - a;
            start = -1;
        }
    }
    return longest;
}

static void drive(void) {
    // A new reader: a look, then the drive from the first frame on. A second look after 0.5 s, then a pause with a look
    // every 2 s.
    load(LF_EMU_MODE_DRIVE, LF_MODULATION_FSK, 38400, 0);
    begin();
    reader(1000, 12000);
    reader(9000000, 0);
    run(12000000);
    assert(first('l', 0) < 16000 && count('L', 0, 12000000) == 0 && count('B', 0, 12000000) == 0);
    assert(count('m', 0, 12000000) == 6 && count('c', 0, 12000000) == 0);
    assert(count('e', 0, 12000000) == count('l', 0, 12000000) && count('s', 0, 12000000) == 0);
    assert(count('l', 0, 9000000) == 6 && count('P', 0, 9000000) == 6);  // the start, the second look, four pauses
    // The watch took no samples, and the card's own signal didn't pass for a field
    assert(windows == 0 && !lent && count('x', 0, 9000000) == 0 && first('x', 9000000) < 11100000);
    assert(pwm_pin == LF_MOD && !m_driven && !timer->on && !pin_level[LF_MOD] && !pin_level[LF_ANT_DRIVER]);

    // The same reader again: a look, and none after 0.5 s
    begin();
    reader(1000, 12000);
    reader(5000000, 0);
    run(8000000);
    assert(first('l', 0) < 16000 && count('m', 0, 8000000) == 3 && count('c', 0, 8000000) == 0);
    assert(count('l', 0, 5000000) == 3 && first('e', 0) - first('l', 0) > 1998000);

    // A reader that turns its field on for 80 ms every 250 ms, from a slot that knows no reader. One pulse is enough to
    // start, and the drive then plays through the gaps. A pulse with one of its pauses still holds a whole frame.
    load(LF_EMU_MODE_DRIVE, LF_MODULATION_FSK, 38400, 0);
    begin();
    for (int i = 0; i < 28; i++) {
        reader(1000 + i * 250000LL, 12000);
        reader(1000 + i * 250000LL + 80000, 0);
    }
    run(10000000);
    assert(first('l', 0) < 16000);
    int whole = 0;
    for (int i = 0; i < 28; i++) {
        const int64_t play = longest_play(1000 + i * 250000LL, 1000 + i * 250000LL + 80000);
        whole += play >= 2 * 38400;
        assert(play > 38400);
    }
    printf("pulses of 80 ms: two whole frames in %d of 28\n", whole);
    assert(whole >= 23);

    // Without an answer the card modulates the load, under the watch. It drives as soon as a look has one.
    load(LF_EMU_MODE_DRIVE, LF_MODULATION_FSK, 38400, 0);
    begin();
    refused_looks = 2;
    reader(1000, 12000);
    reader(4000000, 0);
    run(7000000);
    assert(count('L', 0, 7000000) == 2 && first('l', 0) > 1000000 && first('l', 0) < 1200000 && windows > 10 && !lent);

    // No timer: bursts on the driver, and the field check after each
    load(LF_EMU_MODE_DRIVE, LF_MODULATION_FSK, 38400, 0);
    begin();
    timer_queue_full = true;
    reader(1000, 12000);
    reader(2000000, 0);
    run(3000000);
    assert(count('b', 0, 3000000) == 4 && count('l', 0, 3000000) == 0 && count('x', 2000000, 2600000) == 1);

    // The other modulations never drive
    load(LF_EMU_MODE_DRIVE, LF_MODULATION_PSK, 16384, 0);
    begin();
    reader(1000, 12000);
    reader(2000000, 0);
    run(3000000);
    assert(count('l', 0, 3000000) == 0 && count('b', 0, 3000000) == 0 && count('P', 0, 3000000) == 4);
}

static void pauses_after_whole_frames(void) {
    // While the reader is there, no pause cuts a frame: a driven card, a trimmed one, and one that takes turns
    static const int64_t lengths[] = {38400, 32768, 51200};
    static const uint8_t modes[] = {LF_EMU_MODE_DRIVE, LF_EMU_MODE_TRIM, LF_EMU_MODE_AUTO};
    for (int k = 0; k < 9; k++) {
        load(modes[k / 3], LF_MODULATION_FSK, lengths[k % 3], 0);
        begin();
        reader(1000, 12000);
        reader(60000000, 0);
        run(59000000);
        int64_t start = 0;
        int stops = 0;
        for (int i = 0; i < note_count; i++) {
            if (notes[i].what == 'l' || notes[i].what == 'L') start = notes[i].at;
            if (notes[i].what != '.') continue;
            assert((notes[i].at - start) % (2 * lengths[k % 3]) == 0);
            stops++;
        }
        assert(stops >= 11);
    }
}

static void pulses_get_whole_frames(void) {
    // Whatever a reader's pulses are, no stop cuts a frame that the reader hears. If the watch sees no field, the reader can
    // be back before the card stops.
    static const uint8_t modes[] = {LF_EMU_MODE_STOCK, LF_EMU_MODE_TRIM, LF_EMU_MODE_AUTO};
    static const int on_ms[] = {50, 80, 87, 126, 200, 400};
    int total = 0;
    for (int m = 0; m < 3; m++) {
        int pulses = 0, cut = 0, rates = 0, shortest = 1000, longest = 0;
        for (int k = 0; k < 6; k++) {
            for (int off_ms = 20; off_ms <= 300; off_ms += 4) {
                load(modes[m], LF_MODULATION_FSK, 38400, 0);
                begin();
                pulse_every = (on_ms[k] + off_ms) * 1000;
                pulse_on = on_ms[k] * 1000;
                run(20000000);
                const int n = cut_frames();
                pulses += (int)(20000000 / pulse_every);
                cut += n;
                rates += n > 0;
                if (n > 0 && off_ms < shortest) shortest = off_ms;
                if (n > 0 && off_ms > longest) longest = off_ms;
            }
        }
        printf("mode %d: %d frames cut in %d pulses, at %d pulse rates", modes[m], cut, pulses, rates);
        if (cut > 0) printf(" with the field off for %d to %d ms", shortest, longest);
        printf("\n");
        total += cut;
    }
    fflush(stdout);
    assert(total == 0);
}

static void check_playing(const char *what, int32_t ppm10) {
    printf("%s: the card plays at %.1f ppm, the reader is at %.1f\n", what, playing_ppm10 / 10.0, ppm10 / 10.0);
    fflush(stdout);
    assert(pwm_on && abs(playing_ppm10 - ppm10) <= 10);
}

static void another_reader(void) {
    // Two visits to one reader, so that it is known well. Then one 60 ppm away, which the short check takes for the first.
    load(LF_EMU_MODE_DRIVE, LF_MODULATION_FSK, 38400, 0);
    begin();
    for (int i = 0; i < 2; i++) {
        reader(1000 + i * 10000000LL, 12000);
        reader(3000000 + i * 10000000LL, 0);
    }
    reader_at(20000000, 12000, -486);
    reader_at(50000000, 0, -486);
    run(20100000);
    check_playing("60 ppm away, after 0.1 s", -486);
    run(49000000);
    check_playing("60 ppm away, after 29 s", -486);

    // The reader changes between two pauses of the drive, which doesn't see the gap. The next pause finds the new one.
    static const int32_t others[] = {20000, -486, -1286};
    for (int i = 0; i < 3; i++) {
        load(LF_EMU_MODE_DRIVE, LF_MODULATION_FSK, 38400, 0);
        begin();
        reader(1000, 12000);
        reader(6000000, 0);
        reader_at(6300000, 12000, others[i]);
        reader_at(36000000, 0, others[i]);
        run(5900000);
        check_playing("before the change", -1086);
        while (abs(playing_ppm10 - others[i]) > 10) {
            run(now + 50000);
            assert(now < 8400000);
        }
        const int looks = count('m', 0, now);
        run(now + 700000);
        // A new reader gets its second look 0.5 s later
        assert(count('m', 0, now) == looks + 1);
        run(35000000);
        check_playing("29 s after the change", others[i]);
    }
}

static void high_first_looks(void) {
    // A known reader whose first look of each field reads 30 ppm high, in 8 fields of 1.5 s
    load(LF_EMU_MODE_DRIVE, LF_MODULATION_FSK, 38400, 0);
    begin();
    for (int i = 0; i < 9; i++) {
        reader(1000 + i * 5000000LL, 12000);
        reader(1501000 + i * 5000000LL, 0);
    }
    run(4000000);
    first_look_high = 300;
    for (int i = 1; i < 9; i++) {
        run(101000 + i * 5000000LL);
        check_playing("first looks 30 ppm high, after 0.1 s", -1086);
        run(1401000 + i * 5000000LL);
        check_playing("after 1.4 s", -1086);
        run(4000000 + i * 5000000LL);
    }
}

// What lf_tag_data_loadcb() does around a load of the same card
static void reload(void) {
    const bool was_emulating = lf_emulation_stop();
    lf_emulation_resume(was_emulating);
}

static void drive_and_reload(void) {
    // The unit leaves emulation while the card drives, and comes back. The card drives again, on the driver's pin.
    load(LF_EMU_MODE_DRIVE, LF_MODULATION_FSK, 38400, 0);
    begin();
    reader(1000, 12000);
    reader(9000000, 0);
    run(100000);
    assert(pwm_on && pwm_pin == LF_ANT_DRIVER);
    lf_sense_disable();
    now += 50000;
    pwm_init();
    nrfx_lpcomp_enable();
    NRFX_IRQ_ENABLE(LPCOMP_IRQn);
    run(300000);
    assert(pwm_on && pwm_pin == LF_ANT_DRIVER && lf_emu_trim_drives());

    // A reload with the reader there: the card drives on
    reload();
    assert(m_is_lf_emulating && pwm_on && pwm_pin == LF_ANT_DRIVER);
    run(8900000);
    assert(count('x', 0, now + 1) == 0);

    // The reader has gone, and the drive hasn't noticed yet. A reload mustn't take the card's own signal for a field.
    load(LF_EMU_MODE_DRIVE, LF_MODULATION_FSK, 38400, 0);
    begin();
    reader(1000, 12000);
    reader(1000000, 0);
    run(1200000);
    assert(pwm_on && pwm_pin == LF_ANT_DRIVER);
    reload();
    assert(!m_is_lf_emulating && !pwm_on && count('x', 0, now + 1) == 1 && !timer->on && !lent);
}

static void leave_after_the_field(void) {
    // The unit leaves emulation, or loads the card again, while the card finishes its frames after the field. The next field
    // finds it ready.
    static const uint8_t modes[] = {LF_EMU_MODE_TRIM, LF_EMU_MODE_AUTO};
    int finishing = 0;
    for (int m = 0; m < 2; m++) {
        for (int64_t at = 101000; at < 260000; at += 1700) {
            for (int leave = 0; leave < 2; leave++) {
                load(modes[m], LF_MODULATION_FSK, 38400, 0);
                begin();
                reader(1000, 12000);
                reader(100000, 0);
                reader(300000, 12000);
                reader(400000, 0);
                run(at);
                finishing += pwm_on && m_watch.paused;
                if (leave) {
                    lf_sense_disable();
                    assert(!lent && !timer->on);
                    pwm_init();
                    nrfx_lpcomp_enable();
                    NRFX_IRQ_ENABLE(LPCOMP_IRQn);
                } else {
                    reload();
                }
                assert(!pwm_on && !m_is_lf_emulating);
                run(330000);
                assert(pwm_on && m_is_lf_emulating);
                run(3000000);
                assert(cut_frames() == 0 && !m_is_lf_emulating && !lent && !timer->on);
            }
        }
    }
    assert(finishing > 20);
}

// How many of the pulses that start at from + i * period and last `on` hold two whole frames without a break, on either drive
static int whole_pulses(int64_t from, int64_t period, int64_t on, int n, char drive) {
    int whole = 0;
    for (int i = 0; i < n; i++) {
        const int64_t a = from + i * period, b = a + on;
        for (int k = 0; k < note_count; k++) {
            if (notes[k].what != drive) continue;
            int64_t end = INT64_MAX;
            for (int j = k; j < note_count && end == INT64_MAX; j++) {
                if (notes[j].what == '.') end = notes[j].at;
            }
            const int64_t x = notes[k].at > a ? notes[k].at : a, y = end < b ? end : b;
            if (y - x >= 2 * 38400) {
                whole++;
                break;
            }
        }
    }
    return whole;
}

static void turns(void) {
    // A reader that holds its field for 9 s. Every change of turn stops at the end of two frames, checks the field, moves
    // the PWM to the other pin and hands the SAADC over.
    load(LF_EMU_MODE_AUTO, LF_MODULATION_FSK, 38400, 0);
    begin();
    reader(1000, 12000);
    reader(9000000, 0);
    run(10000000);
    static const int64_t frames[] = {4, 16, 8, 16, 16, 32, 16, 48, 16};
    int turn = 0;
    int64_t start = -1;
    for (int i = 0; i < note_count && turn < 9; i++) {
        const char what = notes[i].what;
        assert(strchr("Bb", what) == NULL);
        if (what == 'L' || what == 'l') {
            assert(start < 0 && what == (turn % 2 ? 'l' : 'L'));
            // The first turn starts at once. A driven one has its look, its render and its crest in front of it.
            assert(turn > 0 || notes[i].at == 1000);
            start = notes[i].at;
        } else if (what == '.' && start >= 0) {
            // All of its frames, or two more
            const int64_t extra = notes[i].at - start - frames[turn] * 38400;
            assert(llabs(extra) < 20 || (turn > 0 && llabs(extra - 2 * 38400) < 20));
            start = -1;
            turn++;
        }
    }
    assert(turn == 9 && count('s', 0, 9000000) == 0 && count('x', 0, 9000000) == 0);
    assert(count('m', 0, 9000000) == count('l', 0, 9000000) && count('P', 0, 9000000) == count('l', 0, 9000000));
    assert(count('x', 0, now) == 1 && !lent && !timer->on && pwm_pin == LF_MOD && !m_driven);

    // Readers that pulse: the HID wall reader, a reader in a printer, a Paradox door. Each has whole frames of both kinds
    // in its pulses.
    static const struct { int on, off, stock, drive; } readers[] = {{87000, 237000, 3, 12}, {126000, 190000, 3, 12}, {80000, 173000, 3, 12}};
    for (int r = 0; r < 3; r++) {
        load(LF_EMU_MODE_AUTO, LF_MODULATION_FSK, 38400, 0);
        begin();
        const int64_t period = readers[r].on + readers[r].off;
        const int n = 24;
        for (int i = 0; i < n; i++) {
            reader(1000 + i * period, 12000);
            reader(1000 + i * period + readers[r].on, 0);
        }
        run(1000 + n * period + 5000000);
        const int stock = whole_pulses(1000, period, readers[r].on, n, 'L');
        const int drive = whole_pulses(1000, period, readers[r].on, n, 'l');
        fprintf(stderr, "ppm, the pulses of %d ms every %d: whole in %d stock and %d driven of %d\n", readers[r].on / 1000, (int)(period / 1000),
               stock, drive, n);
        fflush(stdout);
        assert(stock >= readers[r].stock && drive >= (LF_EMU_AUTO_CARRY ? readers[r].drive : 8));
        // The first pulse is stock from its start on, and the second one is driven
        assert(first('L', 0) == 1000 && first('l', 0) > period && first('l', 0) < period + 16000);
        // The quiet time ends the growth, and it only comes after the last pulse
        assert(count('q', 0, n * period) == 0 && count('q', 0, now) == 1);
        assert(!lent && !timer->on && !m_is_lf_emulating && !m_driven);
        reader(now + 1000, 12000);
        const int64_t again = now;
        run(now + 500000);
        // A stock turn again. After a driven one, it writes the waveform without the trim first.
        assert(first('L', again) <= again + 1000 + 2900 && first('l', again) > again + 100000);
    }

    // Idle polls of a reader that the slot knows don't use up the stock turn, so the card doesn't drive between them. A card
    // that is there for a pulse still gets its driven turn in the next one.
    static const int polls_ms[] = {1, 3, 5, 10, 13, 30, 87};
    for (int k = 0; k < 7; k++) {
        load(LF_EMU_MODE_AUTO, LF_MODULATION_FSK, 38400, 0);
        assert(lf_emu_options_set(SLOT, (lf_emu_slot_options_t) {LF_EMU_MODE_AUTO, LF_EMU_LEARNED_VALID, -109}));
        lf_modulation_t mod = {.modulation = LF_MODULATION_FSK, .bit_cycles = 50, .frame_bits = 96};
        lf_emu_plan_t plan;
        assert(lf_emu_trim_on_load(SLOT, 0, &mod, &plan));
        begin();
        pulse_every = 400000;
        pulse_on = polls_ms[k] * 1000;
        run(10000000);
        assert(count('L', 0, now) > 5 && (count('l', 0, now) > 0) == (polls_ms[k] == 87));
    }

    // Leaving emulation, and a reload, at any moment of the turns
    for (int64_t at = 20000; at < 2200000; at += 7900) {
        for (int leave = 0; leave < 2; leave++) {
            load(LF_EMU_MODE_AUTO, LF_MODULATION_FSK, 38400, 0);
            begin();
            reader(1000, 12000);
            reader(6000000, 0);
            run(at);
            if (leave) {
                lf_sense_disable();
                assert(!lent && !timer->on);
                pwm_init();
                nrfx_lpcomp_enable();
                NRFX_IRQ_ENABLE(LPCOMP_IRQn);
            } else {
                reload();
            }
            run(now + 3000000);
            // Both kinds of turn play again, each on its own pin
            assert(first('l', at) < INT64_MAX && first('L', at) < INT64_MAX);
            assert(pwm_on && pwm_pin == (lf_emu_trim_drives() ? LF_ANT_DRIVER : LF_MOD) && lent == !lf_emu_trim_drives());
            run(9000000);
            assert(!m_is_lf_emulating && !lent && !timer->on && !m_driven);
        }
    }

    // Reader mode during a driven turn, and a field a minute later: stock goes first again
    load(LF_EMU_MODE_AUTO, LF_MODULATION_FSK, 38400, 0);
    begin();
    reader(1000, 12000);
    reader(310000, 0);
    reader(60000000, 12000);
    reader(60130000, 0);
    run(300000);
    assert(lf_emu_trim_drives());
    lf_sense_disable();
    now = 59000000;
    pwm_init();
    nrfx_lpcomp_enable();
    NRFX_IRQ_ENABLE(LPCOMP_IRQn);
    run(61000000);
    assert(first('L', 59000000) < 60004000 && first('l', 59000000) == INT64_MAX);

    // The SAADC is taken: no look, so the slot knows no reader and plays stock in bursts
    load(LF_EMU_MODE_AUTO, LF_MODULATION_FSK, 38400, 0);
    begin();
    adc_taken = true;
    reader(1000, 12000);
    reader(3000000, 0);
    run(4000000);
    assert(count('B', 0, now) >= 5 && count('l', 0, now) == 0 && count('b', 0, now) == 0 && count('x', 0, now) == 1);
    // No timer: turns in bursts, on both pins
    load(LF_EMU_MODE_AUTO, LF_MODULATION_FSK, 38400, 0);
    begin();
    timer_queue_full = true;
    reader(1000, 12000);
    reader(3000000, 0);
    run(4000000);
    assert(count('B', 0, now) >= 2 && count('b', 0, now) >= 2 && count('L', 0, now) == 0 && count('l', 0, now) == 0);
    assert(count('x', 0, now) == 1 && !m_driven);
}

// How many of `n` pulses from `from` on hold one whole frame of a drive, and how many hold two
static void whole_frames(int64_t from, int n, char drive, int *one, int *two) {
    *one = *two = 0;
    int k0 = 0;
    for (int i = 0; i < n; i++) {
        const int64_t a = from + i * pulse_every, b = a + pulse_on;
        int64_t best = 0;
        for (int k = k0; k < note_count && notes[k].at < b; k++) {
            if (notes[k].what != drive) continue;
            int64_t end = INT64_MAX;
            for (int j = k; j < note_count && end == INT64_MAX; j++) {
                if (notes[j].what == '.') end = notes[j].at;
            }
            if (end < a) {
                k0 = k;
                continue;
            }
            int64_t frame = notes[k].at;  // the first frame that starts in the pulse
            if (frame < a) frame += (a - frame + 38399) / 38400 * 38400;
            const int64_t play = (end < b ? end : b) - frame;
            if (play > best) best = play;
        }
        *one += best >= 38400;
        *two += best >= 2 * 38400;
    }
}

static void every_pulse_rate(void) {
    // Whatever a reader's pulses are, both kinds of turn keep reaching them with whole frames. The turns must not lock to the
    // reader's period.
    static const int on_ms[] = {80, 87, 100, 126, 130, 200};
    int pairs = 0, without_two = 0;
    for (int k = 0; k < 6; k++) {
        for (int ms = on_ms[k] + 40; ms <= 1000; ms += 5) {
            load(LF_EMU_MODE_AUTO, LF_MODULATION_FSK, 38400, 0);
            begin();
            pulse_every = ms * 1000;
            pulse_on = on_ms[k] * 1000;
            run(60000000);
            const int64_t from = 1000 + (20000000 / pulse_every + 1) * pulse_every;
            const int n = (int)((59000000 - from) / pulse_every);
            int stock, stock_two, drive, drive_two;
            whole_frames(from, n, 'L', &stock, &stock_two);
            whole_frames(from, n, 'l', &drive, &drive_two);
            if (stock == 0 || drive == 0) printf("%d ms every %d: whole frames in %d stock and %d driven pulses of %d\n", on_ms[k], ms, stock, drive, n), fflush(stdout);
            assert(stock > 0 && drive > 0);
            pairs++;
            if (stock_two == 0) {
                // Only at a reader that is back before the card has noticed that its field was gone
                without_two++;
                assert(on_ms[k] <= 130 && ms - on_ms[k] <= 135);
            }
        }
    }
    printf("%d pulse rates: %d have no pulse with two stock frames\n", pairs, without_two);
    assert(pairs == 1012 && without_two <= 12);
}

static void weak(void) {
    // A field that the watch can't see. LPCOMP does, so the card falls back to plain bursts and doesn't lose the field.
    load(LF_EMU_MODE_TRIM, LF_MODULATION_PSK, 16384, 0);
    begin();
    reader(1000, 320);
    reader(5000000, 0);
    run(6000000);
    assert(count('s', 0, 6000000) == 3 && count('x', 0, 5000000) == 0 && count('x', 0, 6000000) == 1);
    assert(count('P', 0, 5000000) >= 11 && !m_watch.on && !lent);

    // Windows that vary around both levels must not restart a PSK card all the time
    for (int seed = 0; seed < 200; seed++) {
        srand((unsigned)seed);
        load(LF_EMU_MODE_TRIM, LF_MODULATION_PSK, 16384, 0);
        begin();
        noise_floor = 300 + seed;
        reader(1000, 700);
        reader(5000000, 0);
        run(6000000);
        assert(count('s', 0, 5000000) <= 3 && count('x', 0, 6000000) == 1);
    }
    // Such windows mustn't cut the frames of an FSK card either
    for (int seed = 0; seed < 200; seed++) {
        srand((unsigned)seed);
        load(LF_EMU_MODE_TRIM, LF_MODULATION_FSK, 38400, 0);
        begin();
        noise_floor = 300 + seed;
        reader(1000, 700);
        reader(5000000, 0);
        run(6000000);
        assert(cut_frames() == 0 && count('x', 0, 6000000) == 1);
    }

    // Neither sure nor absent: a PSK card plays its bursts, and an FSK card gets the check every 500 ms
    load(LF_EMU_MODE_TRIM, LF_MODULATION_PSK, 16384, 0);
    begin();
    reader(1000, 550);
    reader(5000000, 0);
    run(6000000);
    assert(count('s', 0, 5000000) == 0 && count('x', 0, 6000000) == 1);
    load(LF_EMU_MODE_TRIM, LF_MODULATION_FSK, 38400, 0);
    begin();
    reader(1000, 550);
    reader(5000000, 0);
    run(6000000);
    assert(count('e', 0, 5000000) >= 8 && count('s', 0, 5000000) == 0 && count('x', 0, 6000000) == 1);
}

// What nrfx_saadc_init() and nrfx_saadc_channel_init() do for the battery meter
static void meter(void) {
    saadc.INTEN = saadc.INTENSET = 0x3F;
    saadc.ENABLE = 1;
    saadc.RESOLUTION = 2;
    saadc.CH[0].PSELP = 5;
    saadc.CH[0].PSELN = 0;
    saadc.CH[0].CONFIG = 77;
}

static void busy(void) {
    // Something else has the SAADC: the card plays plain bursts, and doesn't loop without a watch
    static const uint8_t modulations[] = {LF_MODULATION_PSK, LF_MODULATION_FSK};
    for (int i = 0; i < 2; i++) {
        load(LF_EMU_MODE_TRIM, modulations[i], 16384, 0);
        begin();
        adc_taken = true;
        reader(1000, 12000);
        reader(2000000, 0);
        run(3000000);
        assert(count('B', 0, 2000000) == 4 && count('L', 0, 3000000) == 0 && count('x', 0, 3000000) == 1);
        assert(windows == 0 && borrows == 0);
    }
    // The battery meter's set-up takes the SAADC away in the middle of a burst. The watch takes it back.
    load(LF_EMU_MODE_TRIM, LF_MODULATION_PSK, 16384, 0);
    begin();
    reader(1000, 12000);
    reader(300000, 0);
    run(100000);
    meter();
    run(1000000);
    assert(first('x', 300000) < 313000 && !lent);

    // After a boot in a field, the SAADC has its reset values, and the battery meter sets it up at any time. The meter's
    // settings must be there in the end: lf_adc_return() checks them.
    for (int i = 0; i < 2; i++) {
        for (int64_t boot = 20000; boot < 640000; boot += 700) {
            load(LF_EMU_MODE_TRIM, modulations[i], 38400, 0);
            begin();
            saadc.INTEN = saadc.INTENSET = saadc.ENABLE = saadc.RESOLUTION = saadc.CH[0].PSELP = saadc.CH[0].CONFIG = 0;
            reader(1000, 12000);
            reader(700000, 0);
            meter_ready = false;
            run(boot);
            meter();
            meter_ready = true;
            run(1000000);
            assert(!lent && saadc.ENABLE == 1 && saadc.CH[0].PSELP == 5);
        }
    }

    // Without a timer there is no watch, so nothing may loop
    load(LF_EMU_MODE_TRIM, LF_MODULATION_FSK, 38400, 0);
    begin();
    timer_queue_full = true;
    reader(1000, 12000);
    reader(2000000, 0);
    run(3000000);
    assert(count('L', 0, 3000000) == 0 && count('x', 0, 3000000) == 1 && !lent && !m_watch.on);
    // The queue has room again, and so the next field has its watch
    reader(4000000, 12000);
    reader(6000000, 0);
    timer_queue_full = false;
    run(7000000);
    assert(count('L', 4000000, 6000000) >= 1 && count('x', 6000000, 6160000 + 2 * 38400) == 1 && !lent && !timer->on);
}

static void sense_off(void) {
    // Both interrupts are masked before the watch stops. One that came later could start it again.
    load(LF_EMU_MODE_TRIM, LF_MODULATION_PSK, 16384, 0);
    begin();
    reader(1000, 12000);
    run(100000);
    assert(m_watch.on && lent);
    irqs_masked[0] = irqs_masked[1] = false;
    stop_needs_mask = true;
    lf_sense_disable();
    stop_needs_mask = false;
    assert(!m_watch.on && !lent && !timer->on && !m_is_lf_emulating);
    assert(up_cleared && pending_cleared);  // or lf_sense_enable() could play before the PWM is ready
}

static void stock(void) {
    // A stock slot plays as without a watch: bursts, a check after each, no timer and no SAADC
    for (int modulation = LF_MODULATION_ASK; modulation <= LF_MODULATION_PSK; modulation++) {
        load(LF_EMU_MODE_STOCK, (uint8_t)modulation, 16384, 0);
        begin();
        reader(1000, 12000);
        reader(100000, 0);
        reader(130000, 12000);
        reader(3000000, 0);
        run(4000000);
        assert(windows == 0 && borrows == 0 && !timer->on && count('L', 0, 4000000) == 0);
        assert(count('s', 0, 4000000) == 0 && count('m', 0, 4000000) == 0);
        const int bursts = count('B', 0, 4000000);
        assert(bursts == 6);
        // Each burst and its end
        for (int i = 0; i < 2 * bursts; i += 2) {
            assert(notes[i].what == 'B' && notes[i].at == 1000 + i / 2 * (31 * 16384 + 2030) && notes[i + 1].what == '.');
        }
    }
}

int main(void) {
    lf_emu_options_load();
    int caught;
    int64_t stop, back;
    // Shorter than a window: never seen. Up to 5.3 ms: sometimes. Longer: always, within two ticks and a window.
    psk_gap(250, &caught, &stop, &back);
    assert(caught == 0);
    psk_gap(1000, &caught, &stop, &back);
    assert(caught > 50 && caught < 250);
    psk_gap(5000, &caught, &stop, &back);
    assert(caught > 850 && stop <= 10500 && back < 25000);
    static const int64_t sure[] = {5400, 10000, 20000, 30000, 100000};
    for (int i = 0; i < 5; i++) {
        psk_gap(sure[i], &caught, &stop, &back);
        assert(caught == 1000 && stop <= 10500 && back < 25000);
    }
    fsk();
    drive();
    pauses_after_whole_frames();
    pulses_get_whole_frames();
    another_reader();
    high_first_looks();
    drive_and_reload();
    leave_after_the_field();
    turns();
    every_pulse_rate();
    late_start();
    weak();
    busy();
    sense_off();
    stock();
    return 0;
}
"""


def player():
    return source_text(
        PLAYER_FILE, "#define LF_TAG_BURST_TARGET_MS", "static void lpcomp_init("
    ) + source_text(
        PLAYER_FILE, "static void pwm_handler(", "static nrf_pwm_clk_t pwm_clk_for"
    )


def sense_off():
    return source_text(
        PLAYER_FILE, "static void lf_sense_disable(", "static enum {"
    ) + source_text(
        PLAYER_FILE,
        "static bool lf_emulation_stop(",
        "/**@brief Measures the reader's",
    )


class TestLfFieldWatch(unittest.TestCase):
    def test_reader_that_drops_its_field(self):
        for carry in 0, 1:
            with self.subTest(carry=carry):
                out = compile_and_run(
                    MODEL + player() + sense_off() + RUN + TEST,
                    sources=("lf_emu_trim.c", "lf_emu_options.c"),
                    headers=HEADERS,
                    cflags=(
                        "-Wno-unused-variable",
                        "-Wno-unused-function",
                        "-DPROJECT_CHAMELEON_ULTRA",
                        f"-DLF_EMU_AUTO_CARRY={carry}",
                        "-fsanitize=address,undefined",
                        "-fno-sanitize-recover=all",
                    ),
                )
                print(out)


if __name__ == "__main__":
    unittest.main()
