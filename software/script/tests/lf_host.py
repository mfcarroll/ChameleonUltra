"""Compile LF firmware code for the host, with stubs for the nRF SDK headers, and run it."""

import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SOURCE_ROOT = ROOT / "firmware" / "application" / "src"
NFCTAG = SOURCE_ROOT / "rfid" / "nfctag"
LF = NFCTAG / "lf"

# Every source that protocols/lf_protocol_registry.c needs: it names each type in lf_protocol_list.h
REGISTRY_SOURCES = (
    "protocols/em410x.c",
    "protocols/hidprox.c",
    "protocols/idteck.c",
    "protocols/indala.c",
    "protocols/ioprox.c",
    "protocols/jablotron.c",
    "protocols/lf_protocol.c",
    "protocols/lf_protocol_registry.c",
    "protocols/pac.c",
    "protocols/paradox.c",
    "protocols/pyramid.c",
    "protocols/viking.c",
    "protocols/wiegand.c",
    "utils/circular_buffer.c",
    "utils/diphase.c",
    "utils/fskdemod.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
    "utils/manchester.c",
    "../../hex_utils.c",
    "../../parity.c",
    *(f"protocols/thin/{path.name}" for path in LF.glob("protocols/thin/*.c")),
)

STUB_HEADERS = {
    "nrf_pwm.h": r"""
#pragma once
#include <stdint.h>

typedef struct {
    uint16_t channel_0;
    uint16_t channel_1;
    uint16_t channel_2;
    uint16_t counter_top;
} nrf_pwm_values_wave_form_t;

typedef union {
    nrf_pwm_values_wave_form_t *p_wave_form;
} nrf_pwm_values_t;

typedef struct {
    nrf_pwm_values_t values;
    uint16_t length;
    uint32_t repeats;
    uint32_t end_delay;
} nrf_pwm_sequence_t;

#define NRF_PWM_VALUES_LENGTH(array) (sizeof(array) / (sizeof(uint16_t)))
""",
    "nordic_common.h": r"""
#pragma once
#define ARRAY_SIZE(array) (sizeof(array) / sizeof((array)[0]))
#define IS_SET(value, bit) (((value) >> (bit)) & 1)
#define SET_BIT(value, bit) ((value) |= (1U << (bit)))
#define UNUSED_PARAMETER(x) ((void)(x))
""",
    "nrf_log.h": r"""
#pragma once
#define NRF_LOG_MODULE_REGISTER() struct lf_host_log_stub
#define NRF_LOG_ERROR(...) ((void)0)
#define NRF_LOG_WARNING(...) ((void)0)
#define NRF_LOG_INFO(...) ((void)0)
#define NRF_LOG_DEBUG(...) ((void)0)
""",
    "nrf_log_ctrl.h": "#pragma once\n",
    "nrf_log_default_backends.h": "#pragma once\n",
    # Checks a rendered waveform without using the modulators' own code
    "lf_host_wave.h": r"""
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include "utils/lf_bits.h"
#include "utils/lf_modulation.h"

// The waveform's length in PWM ticks
static inline uint32_t lf_host_wave_ticks(const lf_wave_t *w) {
    uint32_t ticks = 0;
    for (uint16_t i = 0; i < w->n; i++) {
        ticks += w->v[i].counter_top;
    }
    return ticks * (w->repeats + 1u);
}

// One byte per tick, 1 while LF_MOD is low (the antenna is undamped). The caller frees it.
static inline uint8_t *lf_host_wave_levels(const lf_wave_t *w) {
    uint8_t *levels = malloc(lf_host_wave_ticks(w));
    uint32_t k = 0;
    for (uint16_t i = 0; i < w->n; i++) {
        const uint16_t compare = w->v[i].channel_0 & 0x7FFF;
        const uint8_t inverted = w->v[i].channel_0 >> 15;
        for (uint16_t repeat = 0; repeat <= w->repeats; repeat++) {
            for (uint16_t t = 0; t < w->v[i].counter_top; t++) {
                levels[k++] = (t < compare) ^ inverted;
            }
        }
    }
    return levels;
}

// Whether the waveform carries this frame, played in a loop as the firmware does. It also checks where the waveform
// wraps, so it fails if a biphase or PSK2 frame needs LF_MODF_TWICE and doesn't have it. It can't check LF_FSK_FIXED,
// because those bits drift away from the bit boundaries.
static inline bool lf_host_wave_matches(const lf_modulation_t *m, const lf_wave_t *w, const uint8_t *frame) {
    const uint32_t total = lf_host_wave_ticks(w);
    const uint32_t bit_ticks = (uint32_t)m->bit_cycles * w->ticks_per_cycle;
    const uint32_t bits = m->frame_bits * ((m->flags & LF_MODF_TWICE) ? 2u : 1u);
    const uint32_t terminator_ticks = (m->flags & LF_MODF_TERMINATOR) ? LF_TERMINATOR_BITS * bit_ticks : 0;
    const bool invert = m->flags & LF_MODF_INVERT;
    if (total == 0 || (m->modulation != LF_MODULATION_FSK && total != bits * bit_ticks + terminator_ticks)) {
        return false;
    }
    uint8_t *levels = lf_host_wave_levels(w);
    bool ok = true;
    // The terminator in half bits, where 1 is damped, the level that starts a Manchester 1. FSK plays the tone of a 1 in
    // the first and third bit.
    static const uint8_t manchester[2 * LF_TERMINATOR_BITS] = {1, 0, 1, 1, 1, 0, 1, 1};
    static const uint8_t nrz[2 * LF_TERMINATOR_BITS] = {1, 1, 0, 0, 1, 1, 0, 0};
    const uint8_t *terminator = m->coding == LF_ASK_NRZ ? nrz : manchester;
    const uint32_t tone = (uint32_t)(invert ? m->sub_div_0 : m->sub_div_1) * w->ticks_per_cycle;
    for (uint32_t t = 0; t < terminator_ticks; t++) {
        if (m->modulation != LF_MODULATION_FSK) {
            ok = ok && levels[t] != terminator[2 * t / bit_ticks];
        } else if (t % (2 * bit_ticks) < (bit_ticks + tone / 2) / tone * tone) {
            ok = ok && levels[t] == (t % (2 * bit_ticks) % tone < tone / 2);
        } else {
            ok = ok && levels[t];
        }
    }
    for (uint32_t i = 0; ok && i < bits; i++) {
        const bool bit = lf_bit_get(frame, (uint16_t)(i % m->frame_bits));
        const bool last_bit = lf_bit_get(frame, (uint16_t)((i + m->frame_bits - 1) % m->frame_bits));
        const uint32_t start = terminator_ticks + i * bit_ticks;
        if (m->modulation == LF_MODULATION_FSK) {
            // The length of the subcarrier period in the middle of the bit
            uint32_t from = (start + bit_ticks / 2) % total;
            while (!levels[from] || levels[(from + total - 1) % total]) {
                from = (from + total - 1) % total;
            }
            uint32_t length = 1;
            while (!levels[(from + length) % total] || levels[(from + length - 1) % total]) {
                length++;
            }
            ok = length == (uint32_t)(bit != invert ? m->sub_div_1 : m->sub_div_0) * w->ticks_per_cycle;
        } else if (m->modulation == LF_MODULATION_PSK) {
            // Compare the bit with the one before, one bit time earlier
            const uint32_t before = (start + total - bit_ticks) % total;
            const bool flip = m->coding == LF_PSK_1 ? bit != last_bit : m->coding == LF_PSK_2 ? bit : bit && !last_bit;
            for (uint32_t t = 0; t < bit_ticks; t++) {
                ok = ok && (levels[start + t] != levels[before + t]) == flip;
            }
        } else {
            const uint8_t first = levels[start];
            const uint8_t second = levels[start + bit_ticks / 2];
            for (uint32_t t = 0; t < bit_ticks / 2; t++) {
                ok = ok && levels[start + t] == first && levels[start + bit_ticks / 2 + t] == second;
            }
            if (m->coding == LF_ASK_NRZ) {
                ok = ok && first == second && first == (bit != invert);
            } else if (m->coding == LF_ASK_MANCHESTER) {
                ok = ok && first != second && second == (bit != invert);
            } else {
                ok = ok && (first != second) == (bit != invert) && first != levels[(start + total - 1) % total];
            }
        }
    }
    free(levels);
    return ok;
}
""",
    # Gives a repeating FSK card to a type's reader and to its decode function
    "lf_host_fsk_card.h": r"""
#pragma once
#include <assert.h>
#include <string.h>
#include "lf_host_wave.h"
#include "protocols/protocols.h"

static inline uint8_t lf_host_random_byte(void) {
    static uint32_t seed = 1;
    seed = seed * 1103515245u + 12345u;
    return (uint8_t)(seed >> 16);
}

// What the type's own reader reports for a real card, whose bits end at the period edge nearest their boundary. The
// reader gets one ADC sample per carrier cycle.
static inline bool lf_host_read_card(const protocol *p, const uint8_t *frame, uint8_t *data) {
    static nrf_pwm_values_wave_form_t v[1024];
    lf_modulation_t card = p->mod;
    card.sub_div_0 = 8;
    card.sub_div_1 = 10;
    card.flags = LF_MODF_FSK_EDGE_SET(LF_FSK_NEAREST);
    lf_wave_t w = {.v = v, .cap = 1024, .ticks_per_cycle = 1};
    assert(lf_wave_render(&card, frame, &w));
    const uint32_t cycles = lf_host_wave_ticks(&w);
    uint8_t *levels = lf_host_wave_levels(&w);
    void *codec = p->alloc();
    p->decoder.start(codec, 0);
    bool found = false;
    for (uint32_t t = 0; !found && t < 5 * cycles; t++) {
        found = p->decoder.feed(codec, levels[t % cycles] ? 3000 : 1000);
    }
    if (found) {
        memcpy(data, p->get_data(codec), p->data_size);
    }
    p->free(codec);
    free(levels);
    return found;
}

// What lf_protocol_search() finds in two frame lengths of the repeating card, from a random bit on
static inline bool lf_host_search_card(const protocol *p, const uint8_t *frame, bool inverted, uint8_t *data) {
    uint8_t window[2 * LF_FRAME_MAX_BYTES] = {0};
    const uint8_t start = lf_host_random_byte();
    for (uint16_t i = 0; i < 2 * p->mod.frame_bits; i++) {
        lf_bit_set(window, i, lf_bit_get(frame, (start + i) % p->mod.frame_bits) != inverted);
    }
    return lf_protocol_search(p, window, 2 * p->mod.frame_bits, data);
}
""",
}

# Every codec uses the functions in this file, so a test doesn't have to list it
ALWAYS = ("utils/lf_bits.c",)


def compile_and_run(
    test_source, sources=(), args=(), cflags=(), stdin=None, headers=None
):
    """
    Compile a C program with firmware sources, run it and return its stdout.

    :param test_source: the C program, as text. It includes firmware headers as the firmware does, for example
        "protocols/protocols.h"
    :param sources: firmware .c files, relative to firmware/application/src/rfid/nfctag/lf
    :param args: command line arguments for the program
    :param cflags: extra compiler flags
    :param stdin: text for the program's standard input
    :param headers: more stub headers, as {file name: text}
    Raises CalledProcessError if the compiler reports a warning or the program fails.
    """
    with tempfile.TemporaryDirectory() as temp_name:
        temp = Path(temp_name)
        for name, text in {**STUB_HEADERS, **(headers or {})}.items():
            (temp / name).write_text(text)
        harness = temp / "lf_host_test.c"
        harness.write_text(test_source)
        binary = temp / "lf_host_test"
        include_dirs = (
            temp,
            LF,
            LF / "utils",
            NFCTAG,
            SOURCE_ROOT / "rfid",
            SOURCE_ROOT / "utils",
            SOURCE_ROOT,
        )
        command = [
            "gcc",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            *(f"-I{path}" for path in include_dirs),
            *cflags,
            str(harness),
            *(str(LF / source) for source in dict.fromkeys((*sources, *ALWAYS))),
            "-lm",
            "-o",
            str(binary),
        ]
        subprocess.run(command, check=True)
        result = subprocess.run(
            [str(binary), *args],
            check=True,
            input=stdin,
            stdout=subprocess.PIPE,
            text=True,
        )
        return result.stdout
