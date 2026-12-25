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

// What the PWM played, one byte per tick
static uint8_t played[1 << 22];
static uint32_t played_ticks;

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
    assert(pwm != NULL && flags == NRFX_PWM_FLAG_STOP);
    play_loops(seq, seq, count / 2 + count % 2, count % 2);
    return 0;
}
static uint32_t nrfx_pwm_complex_playback(const nrfx_pwm_t *pwm, const nrf_pwm_sequence_t *seq0,
                                          const nrf_pwm_sequence_t *seq1, uint16_t count, uint32_t flags) {
    assert(pwm != NULL && flags == NRFX_PWM_FLAG_STOP);
    play_loops(seq0, seq1, count, false);
    return 0;
}

static const nrfx_pwm_t m_broadcast = 0;
static const nrf_pwm_sequence_t *m_pwm_seq;
static uint16_t m_frames_per_burst;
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
    lf_wave_t w = {.v = v, .cap = sizeof(v) / sizeof(v[0]), .ticks_per_cycle = lf_wave_ticks_per_cycle(&mod)};
    assert(lf_wave_render(&mod, frame, &w) && w.repeats == 0);
    uint8_t *expected = lf_host_wave_levels(&w);
    const uint32_t ticks = lf_host_wave_ticks(&w);

    uint8_t ticks_per_cycle;
    m_pwm_seq = lf_protocol_load(&any, frame, &ticks_per_cycle);
    assert(m_pwm_seq != NULL && ticks_per_cycle == w.ticks_per_cycle);
    for (m_frames_per_burst = 2; m_frames_per_burst <= 5; m_frames_per_burst++) {
        play_burst();
        assert(played_ticks == ticks * m_frames_per_burst);
        for (uint16_t i = 0; i < m_frames_per_burst; i++) {
            assert(memcmp(&played[i * ticks], expected, ticks) == 0);
        }
    }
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
    nrfx_pwm_simple_playback(&m_broadcast, m_pwm_seq, 2, NRFX_PWM_FLAG_STOP);
    assert(played_ticks == 2 * 64 * 256 - 15 * 16);
    return 0;
}
"""


class TestBurst(unittest.TestCase):
    def test_every_frame_of_a_burst_is_whole(self):
        play_burst = source_text(
            "rfid/nfctag/lf/lf_tag_em.c",
            "static void play_burst(",
            "static void lf_field_lost(",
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


if __name__ == "__main__":
    unittest.main()
