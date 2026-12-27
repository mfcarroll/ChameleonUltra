#!/usr/bin/env python3
"""
Host test for a card that drives the antenna while a reader turns its field off and on.

It plays the real waveforms from a model of the PWM, which reads the buffer while it plays, and gives lf_drive_phase.c the
samples that LF_RSSI would show. The card must be in phase with the reader's new carrier within three looks, and must play
on unchanged while there is no field.
"""

import unittest

from lf_host import LF, REGISTRY_SOURCES, compile_and_run

TRACKED = (LF / "lf_drive_phase.c").exists()

TEST = r"""
#include <assert.h>
#include <math.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "nrf_pwm.h"
#include "protocols/protocols.h"
#include "utils/lf_carrier.h"
#include "utils/lf_modulation.h"
#include "utils/lf_wave.h"
#ifdef TRACKED
#include "lf_carrier_look.h"
#include "lf_drive_phase.h"
#else
// The card starts at this phase and keeps it
#define LF_DRIVE_PHASE 64
#endif

#define LF_PROTOCOL(name) extern const protocol name;
#include "protocols/lf_protocol_list.h"
#undef LF_PROTOCOL
static const protocol *const types[] = {
#define LF_PROTOCOL(name) &name,
#include "protocols/lf_protocol_list.h"
#undef LF_PROTOCOL
};

static double uniform(void) { return rand() / (RAND_MAX + 1.0); }

// Times are in 16 MHz ticks
static int64_t now;
static const nrf_pwm_sequence_t *wave;
static uint16_t entries;
static nrf_pwm_values_wave_form_t rendered[LF_WAVE_MAX_ENTRIES];

// The reader. A crest of its carrier is at `crest`.
static bool field;
static double crest, cycle;

// The PWM. It has the values of the entry that plays, and reads the next ones at the start of that entry.
static uint16_t playing, frames;
static int64_t entry_start;
static nrf_pwm_values_wave_form_t current, next;
static double phase;  // at the start of the last frame, in ticks after the point where the drive should be
static int changed;
static void pwm_start(int64_t at) {
    playing = 0;
    frames = 0;
    entry_start = at;
    current = lf_wave_buffer()[0];
    next = lf_wave_buffer()[1];
}
static void pwm_play(int64_t t) {
    while (entry_start + current.counter_top <= t) {
        entry_start += current.counter_top;
        playing = (playing + 1) % entries;
        // A value that changes between the earliest and the latest time the PWM reads it would be a race
        assert(memcmp(&next, &lf_wave_buffer()[playing], sizeof(next)) == 0);
        assert(next.channel_1 == (next.channel_0 ^ 0x8000));
        current = next;
        next = lf_wave_buffer()[(playing + 1) % entries];
        changed += current.counter_top != rendered[playing].counter_top;
        if (playing == 0) {
            frames++;
            const double late = (double)entry_start - crest - LF_DRIVE_PHASE;
            phase = late - cycle * round(late / cycle);
        }
    }
}

static void pwm_until(int64_t t);
#ifdef TRACKED
static double level = 4000, ripple = 2000;
static int64_t longest;  // time in one interrupt
static int64_t loop_start, wake;  // wake 0: off
uint32_t lf_carrier_loop_start(void) { return (uint32_t)loop_start; }
uint32_t lf_carrier_count(void) {
    pwm_until(now += 8);
    return (uint32_t)now;
}
void lf_carrier_wake_at(uint32_t count) { wake = now + (int32_t)(count - (uint32_t)now); }
static bool adc_taken, sampling;
static int64_t samples_at;
bool lf_carrier_sample_start(uint16_t n) {
    assert(!sampling && n > 0);
    if (adc_taken) return false;
    samples_at = now + rand() % 160;
    return sampling = true;
}
void lf_carrier_wake_stop(void) { wake = 0; sampling = false; }
static int16_t line[256];
// LF_RSSI, one sample at each time that the SAADC takes one
static void sample(int64_t t) {
    const int64_t k = (t - samples_at) / LF_CARRIER_SAADC_CC;
    const uint16_t compare = current.channel_0 & 0x7FFF;
    const int64_t in = t - 14 - entry_start, edge = current.channel_0 & 0x8000 ? compare : 0;
    const bool low = current.channel_0 & 0x8000 ? in >= compare : in < compare;
    // The card's own signal keeps the line at the top, unless the load has emptied the detector
    double v = 16000;
    if (low && in - edge >= 300) {
        v = 230 + 50 * cos(t * 0.01) + 20 * uniform();
        if (field) v += level + ripple / 2 * cos(2 * M_PI * ((double)t - crest) / cycle);
    }
    if (k < 256) line[k] = (int16_t)(v > 16383 ? 16383 : v);
}
bool lf_carrier_sample_end(int16_t *x, uint16_t n, uint32_t *last) {
    assert(sampling);
    sampling = false;
    const int64_t end = samples_at + (n - 1) * LF_CARRIER_SAADC_CC;
    memcpy(x, line, n * sizeof(x[0]));
    *last = (uint32_t)end;
    return now > end;
}
#endif

#ifdef TRACKED
static int64_t sampled;
static void pwm_until(int64_t t) {
    for (int64_t k = sampling ? (sampled < samples_at ? 0 : (sampled - samples_at) / LF_CARRIER_SAADC_CC + 1) : 0; sampling; k++) {
        const int64_t at = samples_at + k * LF_CARRIER_SAADC_CC;
        if (at > t || k >= 256) break;
        pwm_play(at - 14);
        sample(at);
        sampled = at;
    }
    pwm_play(t);
}
#else
static void pwm_until(int64_t t) { pwm_play(t); }
#endif

static bool late_interrupts;  // some come up to 3 ms late, and the card then waits for its next chance
static void run_until(int64_t t) {
#ifdef TRACKED
    while (wake > 0 && wake <= t) {
        now = wake > now ? wake : now;
        wake = 0;
        now += late_interrupts && rand() % 8 == 0 ? rand() % 48000 : rand() % 160;
        pwm_until(now);
        const int64_t began = now;
        lf_drive_phase_step();
        longest = now - began > longest ? now - began : longest;
    }
#endif
    now = t > now ? t : now;
    pwm_until(now);
}

static void start(const protocol *p, int32_t ppm10) {
    uint8_t ticks_per_cycle;
    assert(lf_protocol_load(p, p->factory_data, &ticks_per_cycle) != NULL);
    wave = lf_protocol_render(ppm10, &ticks_per_cycle);
    assert(wave != NULL && wave->repeats == 0);
    entries = wave->length / 4;
    for (uint16_t i = 0; i < entries; i++) lf_wave_buffer()[i].channel_1 = lf_wave_buffer()[i].channel_0 ^ 0x8000;
#ifdef TRACKED
    uint32_t ticks = 0;
    for (uint16_t i = 0; i < entries; i++) ticks += lf_wave_buffer()[i].counter_top;
#endif
    memcpy(rendered, lf_wave_buffer(), entries * sizeof(rendered[0]));
    cycle = 128.0 / (1.0 + ppm10 / 1e7);
    now += 100000;
    crest = (double)now + uniform() * cycle;
    field = true;
    const int64_t at = (int64_t)llround(crest) + LF_DRIVE_PHASE;
    pwm_start(at);
    now = at;
    phase = 0;
#ifdef TRACKED
    loop_start = at;
    lf_drive_phase_begin(entries, ticks, ppm10);
#endif
}

int main(void) {
    srand(1);
    static const int32_t readers[] = {-1086, 0, 20900, -200000, 200000};
    int cards = 0, restarts = 0, off = 0;
    double worst = 0;
    for (size_t t = 0; t < sizeof(types) / sizeof(types[0]); t++) {
        if (types[t]->mod.modulation != LF_MODULATION_FSK || types[t]->describe != NULL) continue;
        cards++;
        for (int k = 0; k < 40; k++) {
            start(types[t], readers[k % 5]);
            late_interrupts = k % 2;
            const int64_t frame = types[t]->mod.frame_bits * types[t]->mod.bit_cycles * (int64_t)cycle;
            // The reader's field goes and comes back with another phase, 5 times
            for (int r = 0; r < 5; r++) {
                run_until(now + frame * 4 + rand() % frame);
                field = false;
                const int before = changed;
                run_until(now + 16000 + rand() % (6 * frame));
                assert(changed <= before + 1);  // it plays on as it was, but for a shift that was due already
                crest = (double)now + uniform() * cycle;
                field = true;
                // The look that the field came up in can be useless. The next one's shift shows in the frame after it.
                const int64_t look = (480000 + frame - 1) / frame * frame;
                run_until(now + (late_interrupts ? 8 : 3) * look + frame / 2);
                restarts++;
                off += fabs(phase) > 11;
                worst = fabs(phase) > worst ? fabs(phase) : worst;
            }
#ifdef TRACKED
            // A weak field, and a SAADC that something else has, leave the card alone
            level = 300, ripple = 150;
            run_until(now + frame);
            crest += 40;
            const int before = changed;
            run_until(now + 5 * frame);
            assert(changed == before);
            adc_taken = true;
            run_until(now + frame);
            level = 4000, ripple = 2000;
            run_until(now + 5 * frame);
            assert(changed == before);
            adc_taken = false;
            run_until(now + 5 * frame);
            assert(changed > before && fabs(phase) <= 11);
            // Stopped at any moment, it leaves the waveform as it was and gives the SAADC back
            crest += 30;
            run_until(now + 2 * frame + rand() % frame);
            lf_drive_phase_end();
            assert(wake == 0 && !sampling);
#endif
            assert(memcmp(rendered, lf_wave_buffer(), entries * sizeof(rendered[0])) == 0);
        }
    }
    assert(cards >= 5);
#ifdef TRACKED
    assert(longest < 16 * 60);  // the steps themselves never wait
#endif
    printf("%d restarts, %d with the drive more than 11 ticks off, %.0f at most\n", restarts, off, worst);
    return 0;
}
"""


class TestDrivePhase(unittest.TestCase):
    def test_a_restarted_field(self):
        sources = (*REGISTRY_SOURCES, "utils/lf_carrier.c", "utils/line_fit.c")
        cflags = ["-O2", "-Wno-unused-parameter", "-Wno-sign-compare"]
        if TRACKED:
            sources += ("lf_drive_phase.c",)
            cflags.append("-DTRACKED")
        out = compile_and_run(TEST, sources, cflags=cflags)
        self.assertRegex(out, r"^\d+ restarts, 0 with the drive more than 11 ticks off")


if __name__ == "__main__":
    unittest.main()
