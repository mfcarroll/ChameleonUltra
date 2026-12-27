#!/usr/bin/env python3
"""
Host test for the bursts that lf_tag_em.c plays.

It runs the real play_burst() on a model of nrfx's playback functions and compares what the antenna does with the
frame's waveform. The model follows Nordic's nRF52840 specification: the PWM ignores REFRESH, the driver's `repeats`,
for the last entry before LOOPSDONE.
"""

import unittest

from lf_host import compile_and_run
from test_lf_commands import source_text

PLAYER = r"""
#include <assert.h>
#include <stdlib.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_wave.h"

typedef int nrfx_pwm_t;
#define NRFX_PWM_FLAG_STOP 1
#define NRFX_PWM_FLAG_LOOP 2
#define NRFX_PWM_FLAG_NO_EVT_FINISHED 0x20
#define NRFX_PWM_FLAG_START_VIA_TASK 0x80

// What the PWM played, one byte per tick
static uint8_t played[1 << 22];
static uint32_t played_ticks;

// Whether the burst starts at a phase of the carrier. The PWM then waits for its start task.
static bool phased, started;
static bool looping;  // the PWM starts over after `count` playbacks. The model plays them once.
static uint32_t start_flags(void) {
    return (looping ? NRFX_PWM_FLAG_LOOP | NRFX_PWM_FLAG_NO_EVT_FINISHED : NRFX_PWM_FLAG_STOP) |
           (phased ? NRFX_PWM_FLAG_START_VIA_TASK : 0);
}
static bool lf_emu_trim_on_burst(uint8_t *offset) {
    *offset = 77;
    return phased;
}
static void lf_carrier_start_burst(uint32_t start_task, uint8_t offset, uint32_t frame_ticks, uint16_t frames) {
    assert(phased && !started && start_task == 0x4001C008 && offset == 77);
    assert(!looping && frame_ticks * frames == played_ticks);
    started = true;
}

static void lf_carrier_start_loop(uint32_t start_task, uint8_t offset, uint32_t frame_ticks, uint16_t frames) {
    assert(phased && looping && !started && start_task == 0x4001C008 && offset == 77 && frames == 0);
    assert(frame_ticks * 2 == played_ticks);
    started = true;
}
typedef struct { int32_t trim_ppm10; } lf_emu_trim_status_t;
static void lf_emu_trim_status(lf_emu_trim_status_t *s) { s->trim_ppm10 = -1086; }
static void lf_drive_phase_begin(uint16_t entries, uint32_t frame_ticks, int32_t ppm10) {
    assert(started && entries > 0 && frame_ticks * 2 == played_ticks && ppm10 == -1086);
}

static void play_sequence(const nrf_pwm_sequence_t *seq, bool loops_done) {
    const uint16_t entries = seq->length / 4;
    assert(entries > 0 && seq->length % 4 == 0 && seq->end_delay == 0);
    for (uint16_t i = 0; i < entries; i++) {
        const uint32_t repeats = loops_done && i == entries - 1 ? 0 : seq->repeats;
        lf_wave_t one = {.v = &seq->values.p_wave_form[i], .n = 1, .repeats = (uint16_t)repeats};
        const uint32_t ticks = lf_host_wave_ticks(&one);
        assert(played_ticks + ticks <= sizeof(played));
        uint8_t *levels = lf_host_wave_levels(&one);
        memcpy(&played[played_ticks], levels, ticks);
        played_ticks += ticks;
        free(levels);
    }
}

// Sequences 0 and 1 in turn, `loops` times. An odd simple playback starts at sequence 1.
static void play_loops(const nrf_pwm_sequence_t *seq0, const nrf_pwm_sequence_t *seq1, uint16_t loops, bool skip_first) {
    played_ticks = 0;
    for (uint16_t i = 0; i < loops; i++) {
        if (i > 0 || !skip_first) {
            play_sequence(seq0, false);
        }
        play_sequence(seq1, i == loops - 1);
    }
}
static uint32_t nrfx_pwm_simple_playback(const nrfx_pwm_t *pwm, const nrf_pwm_sequence_t *seq, uint16_t count,
                                         uint32_t flags) {
    assert(pwm != NULL && flags == start_flags());
    play_loops(seq, seq, count / 2 + count % 2, count % 2);
    return phased ? 0x4001C008 : 0;
}
static uint32_t nrfx_pwm_complex_playback(const nrfx_pwm_t *pwm, const nrf_pwm_sequence_t *seq0,
                                          const nrf_pwm_sequence_t *seq1, uint16_t count, uint32_t flags) {
    assert(pwm != NULL && flags == start_flags());
    play_loops(seq0, seq1, count, false);
    return phased ? 0x4001C008 : 0;
}

static const nrfx_pwm_t m_broadcast = 0;
static const nrf_pwm_sequence_t *m_pwm_seq;
static uint16_t m_frames_per_burst;
static uint32_t m_frame_ticks;
#define LF_TAG_BURST_TARGET_MS 500
"""

TEST = r"""
static lf_modulation_t mod;
static bool describe(const uint8_t *data, lf_modulation_t *m) {
    (void)data;
    *m = mod;
    return true;
}
static bool encode(const uint8_t *data, uint8_t *frame) {
    memcpy(frame, data, LF_FRAME_MAX_BYTES);
    return true;
}
static const protocol any = {.data_size = LF_FRAME_MAX_BYTES, .describe = describe, .encode = encode};

static void check(const uint8_t *frame) {
    // The frame's waveform, one entry per period
    static nrf_pwm_values_wave_form_t v[2 * LF_FRAME_MAX_BITS * 64];
    lf_wave_t w = {.v = v, .cap = sizeof(v) / sizeof(v[0]), .ticks_per_cycle = lf_wave_ticks_per_cycle(&mod, false), .psk_periods = 1};
    assert(lf_wave_render(&mod, frame, &w) && w.repeats == 0);
    uint8_t *expected = lf_host_wave_levels(&w);
    const uint32_t ticks = lf_host_wave_ticks(&w);

    uint8_t ticks_per_cycle;
    phased = !phased;
    m_pwm_seq = lf_protocol_load(&any, frame, &ticks_per_cycle);
    assert(m_pwm_seq != NULL && ticks_per_cycle == w.ticks_per_cycle);
    m_frame_ticks = ticks;
    for (m_frames_per_burst = 2; m_frames_per_burst <= 5; m_frames_per_burst++) {
        started = false;
        play_burst();
        assert(started == phased);
        assert(played_ticks == ticks * m_frames_per_burst);
        for (uint16_t i = 0; i < m_frames_per_burst; i++) {
            assert(memcmp(&played[i * ticks], expected, ticks) == 0);
        }
    }
    // Without bursts, each loop is two whole frames
    looping = true;
    started = false;
    m_frames_per_burst = 13;
    play_loop();
    assert(started == phased);
    looping = false;
    assert(played_ticks == 2 * ticks && memcmp(played, expected, ticks) == 0 && memcmp(&played[ticks], expected, ticks) == 0);
    free(expected);
}

int main(void) {
    static const uint8_t rates[] = {8, 16, 32, 64, 128};
    static const uint16_t lengths[] = {1, 2, 64, 224};
    uint8_t frame[LF_FRAME_MAX_BYTES];
    srand(1);
    for (size_t r = 0; r < sizeof(rates); r++) {
        for (size_t l = 0; l < sizeof(lengths) / sizeof(lengths[0]); l++) {
            for (size_t i = 0; i < sizeof(frame); i++) {
                frame[i] = (uint8_t)rand();
            }
            mod = (lf_modulation_t) {
                .modulation = LF_MODULATION_ASK, .coding = LF_ASK_MANCHESTER, .bit_cycles = rates[r], .frame_bits = lengths[l],
            };
            check(frame);
            mod.modulation = LF_MODULATION_PSK;
            for (mod.coding = LF_PSK_1; mod.coding <= LF_PSK_3; mod.coding++) {
                for (mod.sub_div_0 = 2; mod.sub_div_0 <= 8; mod.sub_div_0 *= 2) {
                    mod.flags = 0;
                    check(frame);
                    mod.flags = LF_MODF_TWICE;
                    check(frame);
                }
            }
        }
    }

    // The fault that play_burst() avoids. Indala's bit has 16 periods, and the burst's last bit gets one of them.
    mod = (lf_modulation_t) {
        .modulation = LF_MODULATION_PSK, .coding = LF_PSK_1, .bit_cycles = 32, .sub_div_0 = 2, .frame_bits = 64,
    };
    check(frame);
    phased = false;
    nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, 2, NRFX_PWM_FLAG_STOP);
    assert(played_ticks == 2 * 64 * 256 - 15 * 16);
    return 0;
}
"""


CLOCK_PRELUDE = r"""
#include <assert.h>
#include <stddef.h>

#include "nrf_pwm.h"
#include "utils/lf_modulation.h"

typedef enum { NRF_PWM_CLK_16MHz, NRF_PWM_CLK_1MHz, NRF_PWM_CLK_125kHz } nrf_pwm_clk_t;
#define LF_TAG_BURST_TARGET_MS 500
#define LF_TAG_BURST_MIN_FRAMES 2
#define LF_TAG_BURST_MAX_FRAMES 255
static const nrf_pwm_sequence_t *m_pwm_seq;
static nrf_pwm_clk_t m_pwm_clk;
static uint16_t m_frames_per_burst;
static uint32_t m_frame_ticks;
"""

CLOCK_TEST = r"""
int main(void) {
    // One frame of 128 bits at RF/32, as entries of one bit
    static nrf_pwm_values_wave_form_t v[128];
    const nrf_pwm_sequence_t seq = {.values.p_wave_form = v, .length = 4 * 128};
    static const struct {
        uint8_t ticks_per_cycle;
        nrf_pwm_clk_t clock;
        uint16_t frames;
    } cases[] = {
        {1, NRF_PWM_CLK_125kHz, 16},  // 32.8 ms
        {8, NRF_PWM_CLK_1MHz, 16},    // 32.8 ms
        {LF_TICKS_PER_CYCLE_134, NRF_PWM_CLK_16MHz, 17},  // 30.5 ms
        {LF_TICKS_PER_CYCLE_TRIM, NRF_PWM_CLK_16MHz, 16},  // 32.8 ms
    };
    m_pwm_seq = &seq;
    for (size_t c = 0; c < sizeof(cases) / sizeof(cases[0]); c++) {
        for (size_t i = 0; i < 128; i++) {
            v[i].counter_top = 32 * cases[c].ticks_per_cycle;
        }
        m_pwm_clk = pwm_clk_for_ticks(cases[c].ticks_per_cycle);
        assert(m_pwm_clk == cases[c].clock);
        update_frames_per_burst();
        assert(m_frames_per_burst == cases[c].frames && m_frame_ticks == 128u * 32 * cases[c].ticks_per_cycle);
    }
    return 0;
}
"""

LOAD_PRELUDE = r"""
#include <assert.h>
#include <string.h>

#include "lf_emu_trim.h"
#include "nrf_log.h"
#include "protocols/protocols.h"

typedef enum { NRF_PWM_CLK_16MHz, NRF_PWM_CLK_1MHz, NRF_PWM_CLK_125kHz } nrf_pwm_clk_t;
typedef struct {
    uint16_t length;
    uint8_t *buffer;
} tag_data_buffer_t;
#define LF_TAG_BURST_TARGET_MS 500
#define LF_TAG_BURST_MIN_FRAMES 2
#define LF_TAG_BURST_MAX_FRAMES 255
static const nrf_pwm_sequence_t *m_pwm_seq;
static nrf_pwm_clk_t m_pwm_clk;
static uint16_t m_frames_per_burst;
static uint32_t m_frame_ticks;
static tag_specific_type_t m_tag_type;
static enum { LF_SENSE_STATE_NONE, LF_SENSE_STATE_ENABLE } m_lf_sense_state = LF_SENSE_STATE_ENABLE;

// The clock that the PWM gets when it starts again after a load
static nrf_pwm_clk_t started_clk;
static bool lf_emulation_stop(void) { return true; }
static void lf_emulation_resume(bool was_emulating) {
    assert(was_emulating);
    started_clk = m_pwm_clk;
}

static void render_trim(const lf_emu_plan_t *plan);

// The policy, which trims by -108.6 ppm if the test says so
static bool trim;
static uint8_t tag_emulation_get_slot(void) { return 5; }
static tag_data_buffer_t *get_buffer_by_tag_type(tag_specific_type_t type);
void lf_tag_data_reload(tag_specific_type_t type);
int lf_tag_data_loadcb(tag_specific_type_t type, tag_data_buffer_t *buffer);
bool lf_emu_trim_on_load(uint8_t slot, uint8_t emu_flags, const lf_modulation_t *m, lf_emu_plan_t *plan) {
    assert(slot == 5 && (emu_flags == LF_EMU_TRIM) == (m != NULL));
    if (!trim || m == NULL) {
        return false;
    }
    plan->trim_ppm10 = -1086;
    return true;
}

// Type 105 is a thin codec, and its air format changes from case to case
static lf_modulation_t mod;
static bool describe(const uint8_t *data, lf_modulation_t *m) {
    (void)data;
    *m = mod;
    return true;
}
static bool encode(const uint8_t *data, uint8_t *frame) {
    memcpy(frame, data, 8);
    return true;
}
#define THIN_TYPE ((tag_specific_type_t)105)
const protocol *lf_protocol_find(tag_specific_type_t type) {
    static const protocol thin = {
        .data_size = 8, .describe = describe, .encode = encode, .emu_flags = LF_EMU_TRIM,
    };
    return type == THIN_TYPE ? &thin : NULL;
}
"""

LOAD_TEST = r"""
static uint8_t slot_data[LF_PROTOCOL_DATA_MAX] = {1, 2, 3, 4, 5, 6, 7, 8};
static tag_data_buffer_t slot_buffer = {sizeof(slot_data), slot_data};
static tag_data_buffer_t *get_buffer_by_tag_type(tag_specific_type_t type) {
    (void)type;
    return &slot_buffer;
}

static void load(tag_specific_type_t type, nrf_pwm_clk_t clock, uint16_t frames) {
    uint8_t data[LF_PROTOCOL_DATA_MAX] = {1, 2, 3, 4, 5, 6, 7, 8};
    tag_data_buffer_t buffer = {sizeof(data), data};
    assert(lf_tag_data_loadcb(type, &buffer) > 0);
    assert(m_tag_type == type && started_clk == clock && m_frames_per_burst == frames);
}

int main(void) {
    const lf_modulation_t ask = {
        .modulation = LF_MODULATION_ASK, .coding = LF_ASK_MANCHESTER, .bit_cycles = 32, .frame_bits = 64,
    };
    const lf_modulation_t psk = {
        .modulation = LF_MODULATION_PSK, .coding = LF_PSK_1, .bit_cycles = 32, .sub_div_0 = 2, .frame_bits = 64,
    };
    mod = ask;
    load(THIN_TYPE, NRF_PWM_CLK_125kHz, 31);
    mod.flags = LF_MODF_CARRIER_134;
    load(THIN_TYPE, NRF_PWM_CLK_16MHz, 33);
    mod = psk;
    load(THIN_TYPE, NRF_PWM_CLK_1MHz, 31);
    // A type doesn't keep the clock of the slot before it
    mod = ask;
    load(THIN_TYPE, NRF_PWM_CLK_125kHz, 31);
    mod = psk;
    mod.flags = LF_MODF_CARRIER_134;
    load(THIN_TYPE, NRF_PWM_CLK_16MHz, 33);

    // A trimmed card plays at 16 MHz, and its frame is 108.6 ppm longer: 28 ticks of 2048 * 128. The next stock load
    // gets its own clock back.
    trim = true;
    mod = psk;
    load(THIN_TYPE, NRF_PWM_CLK_16MHz, 31);
    uint32_t ticks = 0;
    for (size_t i = 0; i < m_pwm_seq->length / 4u; i++) {
        ticks += m_pwm_seq->values.p_wave_form[i].counter_top;
    }
    assert(ticks * (m_pwm_seq->repeats + 1) == 2048 * 128 + 28);
    trim = false;
    load(THIN_TYPE, NRF_PWM_CLK_1MHz, 31);

    // A change of the slot's options loads the card again, but only the card that is loaded
    trim = true;
    lf_tag_data_reload(TAG_TYPE_HID_PROX);
    assert(m_pwm_clk == NRF_PWM_CLK_1MHz);
    lf_tag_data_reload(THIN_TYPE);
    assert(m_pwm_clk == NRF_PWM_CLK_16MHz && started_clk == NRF_PWM_CLK_16MHz);
    m_tag_type = TAG_TYPE_UNDEFINED;
    started_clk = NRF_PWM_CLK_125kHz;
    lf_tag_data_reload(TAG_TYPE_UNDEFINED);
    lf_tag_data_reload(THIN_TYPE);
    assert(started_clk == NRF_PWM_CLK_125kHz);
    return 0;
}
"""


class TestBurst(unittest.TestCase):
    def test_every_frame_of_a_burst_is_whole(self):
        play_burst = source_text(
            "rfid/nfctag/lf/lf_tag_em.c",
            "static void play_burst(",
            "// Whether the PWM plays on LF_ANT_DRIVER",
        ) + source_text(
            "rfid/nfctag/lf/lf_tag_em.c",
            "// How long a card that drives the antenna plays",
            "// Gives the PWM the pin",
        )
        compile_and_run(
            PLAYER + play_burst + TEST,
            sources=(
                "protocols/lf_protocol.c",
                "utils/lf_modulation.c",
                "utils/lf_wave.c",
            ),
            cflags=("-fsanitize=address,undefined", "-fno-sanitize-recover=all"),
        )

    def test_clock_and_burst_length(self):
        path = "rfid/nfctag/lf/lf_tag_em.c"
        clock = source_text(
            path, "static nrf_pwm_clk_t pwm_clk_for_ticks(", "static void pwm_init("
        )
        frames = source_text(
            path,
            "static void update_frames_per_burst(",
            "/** @brief lf card data loader",
        )
        compile_and_run(CLOCK_PRELUDE + clock + frames + CLOCK_TEST)

    def test_load_sets_the_clock(self):
        path = "rfid/nfctag/lf/lf_tag_em.c"
        sizes = source_text(
            "rfid/nfctag/lf/lf_tag_em.h",
            "#define LF_EM410X_TAG_ID_SIZE",
            "void lf_tag_125khz_sense_switch(",
        )
        clock = source_text(
            path, "static nrf_pwm_clk_t pwm_clk_for_ticks(", "static void pwm_init("
        )
        load = source_text(
            path, "static int lf_tag_data_load(", "bool lf_tag_data_factory("
        )
        compile_and_run(
            LOAD_PRELUDE + sizes + clock + load + LOAD_TEST,
            sources=(
                "protocols/lf_protocol.c",
                "utils/lf_modulation.c",
                "utils/lf_wave.c",
            ),
        )


if __name__ == "__main__":
    unittest.main()
