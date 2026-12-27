#!/usr/bin/env python3
"""
Host test for the two interrupt handlers in lf_tag_em.c that play a card, with and without the trim.

It runs the handlers' own code and writes down what they do in order.
"""

import unittest

from lf_host import compile_and_run
from test_lf_commands import source_text

PRELUDE = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "lf_carrier_look.h"
#include "lf_drive_phase.h"
#include "lf_emu_trim.h"
#include "nrf_log.h"
#include "nrf_pwm.h"

typedef enum { NRF_LPCOMP_EVENT_UP, NRF_LPCOMP_EVENT_DOWN } nrf_lpcomp_event_t;
typedef enum { NRFX_PWM_EVT_STOPPED, NRFX_PWM_EVT_FINISHED } nrfx_pwm_evt_type_t;
#define RGB_BLUE 0
#define TAG_FIELD_LED_ON()
#define ANT_NO_MOD() note("no_mod")

static char done[400];
static void note(const char *what) {
    strcat(done, what);
    strcat(done, " ");
}
static volatile bool m_is_lf_emulating, g_is_tag_emulating;
static bool g_usb_led_marquee_enable, field, pwm_on, render_wanted;
static const nrf_pwm_sequence_t sequence, *m_pwm_seq = &sequence;
static enum { LF_SENSE_STATE_DISABLE, LF_SENSE_STATE_ENABLE } m_lf_sense_state = LF_SENSE_STATE_ENABLE;

static void sleep_timer_stop(void) {}
static void set_slot_light_color(int color) { (void)color; }
static void nrfx_lpcomp_disable(void) { note("lpcomp_off"); }
static void field_settle(void) { note("drain"); }
static bool is_lf_field_exists(void) { note("check"); return field; }
// The field watch, which test_lf_field_watch.py tests
#define LF_WATCH_MISSES 3
typedef enum { WATCH_NONE, WATCH_LOOP, WATCH_BURST, WATCH_DRIVE } watch_mode_t;
static watch_mode_t mode;
static struct { bool on, trusted, stop_was_absent; uint8_t misses; } m_watch;
static watch_mode_t watch_mode(void) { return mode; }
#define LF_TAG_BURST_TARGET_MS 500
static void watch_release(void) { note("release"); }
// A card that takes turns, which test_lf_field_watch.py tests
static int m_quiet_timer;
bool lf_emu_trim_takes_turns(void) { return false; }
bool lf_emu_trim_turn_over(uint16_t ms, bool seen) { (void)ms; (void)seen; return false; }
#define app_timer_stop(timer) ((void)(timer))
static void lf_play(void) { assert(!pwm_on); pwm_on = true; note("play"); }
void lf_drive_phase_end(void) { assert(!pwm_on); }
static void lf_field_lost(void) { m_is_lf_emulating = false; note("lost"); }

void lf_emu_trim_on_field_lost(void) { note("on_field_lost"); }
static uint16_t wait_us;
uint16_t lf_emu_trim_start_wait_us(void) { return wait_us; }
static void bsp_delay_us(int us) { assert(!pwm_on && us == wait_us && us > 0); note("wait"); }
// Neither the measurement nor the render may run while the PWM plays
bool lf_emu_trim_on_field(lf_emu_plan_t *plan) {
    assert(!pwm_on && m_is_lf_emulating);
    note("on_field");
    plan->trim_ppm10 = 1;
    return render_wanted;
}
bool lf_emu_trim_on_burst_end(lf_emu_plan_t *plan) {
    assert(!pwm_on && m_is_lf_emulating);
    note("on_burst_end");
    plan->trim_ppm10 = 2;
    return render_wanted;
}
static void render_trim(const lf_emu_plan_t *plan) {
    assert(!pwm_on);
    note(plan->trim_ppm10 == 1 ? "render1" : "render2");
}
bool lf_carrier_look(lf_carrier_result_t *r) {
    assert(!pwm_on);
    r->ppm10 = 3;
    note("look");
    return true;
}
static bool lf_emulation_stop(void) {
    const bool was = m_is_lf_emulating;
    pwm_on = m_is_lf_emulating = false;
    note("stop");
    return was;
}
static void lf_emulation_resume(bool was) { note(was ? "resume_was" : "resume"); }
"""

TEST = r"""
static void expect(const char *what) {
    if (strcmp(done, what) != 0) {
        printf("got      %s\nexpected %s\n", done, what);
        fflush(stdout);
        assert(false);
    }
    done[0] = 0;
}
static void burst_ends(void) {
    pwm_on = false;
    pwm_handler(NRFX_PWM_EVT_STOPPED);
}

int main(void) {
    field = true;
    for (int trimmed = 0; trimmed < 2; trimmed++) {
        render_wanted = trimmed;
        lpcomp_event_handler(NRF_LPCOMP_EVENT_UP);
        expect(trimmed ? "lpcomp_off on_field render1 play " : "lpcomp_off on_field play ");
        // A second event during the field has no effect
        lpcomp_event_handler(NRF_LPCOMP_EVENT_UP);
        expect("");
        burst_ends();
        expect(trimmed ? "no_mod release drain check on_burst_end render2 play " : "no_mod release drain check on_burst_end play ");
        // No measurement without a field
        field = false;
        burst_ends();
        expect("no_mod release drain check lost ");
        field = true;
    }
    // The late start comes after the render, and only at a field's start
    m_is_lf_emulating = pwm_on = false;
    wait_us = 500;
    lpcomp_event_handler(NRF_LPCOMP_EVENT_UP);
    expect("lpcomp_off on_field render1 wait play ");
    burst_ends();
    expect("no_mod release drain check on_burst_end render2 play ");
    m_is_lf_emulating = pwm_on = false;
    wait_us = 0;
    // With the watch, LPCOMP goes off again after the check. If the watch saw no field and the check finds one, the
    // reader has started again. The third time in a row, the watch isn't trusted any more.
    mode = WATCH_BURST;
    lpcomp_event_handler(NRF_LPCOMP_EVENT_UP);
    assert(m_watch.trusted && m_watch.misses == 0);
    done[0] = 0;
    burst_ends();
    expect("no_mod release drain check on_burst_end render2 lpcomp_off play ");
    m_watch.on = m_watch.stop_was_absent = true;
    for (int i = 1; i <= 3; i++) {
        burst_ends();
        expect("no_mod release drain check on_field_lost on_field render1 lpcomp_off play ");
        assert(m_watch.misses == i && m_watch.trusted == (i < 3));
    }
    m_watch.on = m_is_lf_emulating = pwm_on = false;
    // No card is loaded
    m_pwm_seq = NULL;
    lpcomp_event_handler(NRF_LPCOMP_EVENT_UP);
    expect("");
    m_pwm_seq = &sequence;

    // A look on request stops the card, and only works in emulation mode
    lf_carrier_result_t r;
    lpcomp_event_handler(NRF_LPCOMP_EVENT_UP);
    done[0] = 0;
    assert(lf_tag_carrier_look(&r) && r.ppm10 == 3);
    expect("stop look resume_was ");
    m_lf_sense_state = LF_SENSE_STATE_DISABLE;
    assert(!lf_tag_carrier_look(&r));
    expect("");
    return 0;
}
"""


class TestLfTrimPlayer(unittest.TestCase):
    def test_handlers(self):
        path = "rfid/nfctag/lf/lf_tag_em.c"
        handlers = (
            source_text(
                path, "static void lpcomp_event_handler(", "static void lpcomp_init("
            )
            + source_text(
                path, "static void pwm_handler(", "static nrf_pwm_clk_t pwm_clk_for"
            )
            + source_text(path, "bool lf_tag_carrier_look(", "/**@brief Forget the")
        )
        compile_and_run(PRELUDE + handlers + TEST)


if __name__ == "__main__":
    unittest.main()
