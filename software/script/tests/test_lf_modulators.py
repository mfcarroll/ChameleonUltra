#!/usr/bin/env python3
"""Host tests for the shared LF modulators in utils/lf_modulation.c."""

import hashlib
import json
import unittest

from lf_host import compile_and_run
from test_lf_wave_golden import GOLDEN, PROTOCOL_CFLAGS, SOURCES, TYPES, make_inputs

# The description that gives each type's waveform in the golden files.
# modulation, coding, bit_cycles, sub_div_0, sub_div_1, flags, frame_bits
DESCRIPTIONS = {
    "em410x_64": "LF_MODULATION_ASK, LF_ASK_MANCHESTER, 64, 0, 0, 0, 64",
    "em410x_electra": "LF_MODULATION_ASK, LF_ASK_MANCHESTER, 64, 0, 0, 0, 128",
    "viking": "LF_MODULATION_ASK, LF_ASK_MANCHESTER, 32, 0, 0, 0, 64",
    "pac": "LF_MODULATION_ASK, LF_ASK_NRZ, 32, 0, 0, 0, 128",
    # The firmware plays Jablotron at 62 cycles per bit. The card is RF/64.
    "jablotron": "LF_MODULATION_ASK, LF_ASK_BIPHASE, 62, 0, 0, LF_MODF_INVERT | LF_MODF_TWICE, 64",
    "hidprox": "LF_MODULATION_FSK, 0, 50, 8, 10, LF_MODF_FSK_EDGE_SET(LF_FSK_NEAREST), 96",
    "ioprox": "LF_MODULATION_FSK, 0, 64, 8, 10, LF_MODF_FSK_EDGE_SET(LF_FSK_WHOLE_FRAME), 64",
    "paradox": "LF_MODULATION_FSK, 0, 50, 8, 10, LF_MODF_FSK_EDGE_SET(LF_FSK_NEAREST), 96",
    "pyramid": "LF_MODULATION_FSK, 0, 50, 8, 10, LF_MODF_FSK_EDGE_SET(LF_FSK_CEIL), 128",
    "indala": "LF_MODULATION_PSK, LF_PSK_1, 32, 2, 0, 0, 64",
    "idteck": "LF_MODULATION_PSK, LF_PSK_1, 32, 2, 0, 0, 64",
}

# Reads "<type> <data as hex>" lines, takes the frame from the type's T5577 blocks and prints the shared modulator's
# waveform as test_lf_wave_golden.py's harness does.
EXISTING_TYPES = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "hex_utils.h"
#include "protocols/em410x.h"
#include "protocols/hidprox.h"
#include "protocols/idteck.h"
#include "protocols/indala.h"
#include "protocols/ioprox.h"
#include "protocols/jablotron.h"
#include "protocols/pac.h"
#include "protocols/paradox.h"
#include "protocols/viking.h"
#include "utils/lf_modulation.h"

static uint8_t hidprox_blocks(uint8_t *data, uint32_t *blks) {
    wiegand_card_t card = {
        .format = data[0],
        .facility_code = bytes_to_num(data + 1, 4),
        .card_number = ((uint64_t)data[5] << 32) | bytes_to_num(data + 6, 4),
        .issue_level = data[10],
        .oem = bytes_to_num(data + 11, 2),
    };
    return hidprox_t55xx_writer(&card, blks);
}

// The slot holds the frame as it goes on the air
static uint8_t pyramid_blocks(uint8_t *data, uint32_t *blks) {
    for (int i = 0; i < 4; i++) {
        blks[1 + i] = bytes_to_num(data + 4 * i, 4);
    }
    return 5;
}

#define em410x_64_blocks em410x_t55xx_writer
#define em410x_electra_blocks em410x_electra_t55xx_writer
#define viking_blocks viking_t55xx_writer
#define pac_blocks pac_t55xx_writer
#define jablotron_blocks jablotron_t55xx_writer
#define ioprox_blocks ioprox_t55xx_writer
#define paradox_blocks paradox_t55xx_writer
#define indala_blocks indala_t55xx_writer
#define idteck_blocks idteck_t55xx_writer

static const struct {
    const char *name;
    uint8_t (*blocks)(uint8_t *data, uint32_t *blks);
    lf_modulation_t mod;
} types[] = {
@TYPES@
};

int main(void) {
    char name[32];
    char hex[64];
    while (scanf("%31s %63s", name, hex) == 2) {
        uint8_t data[32] = {0};
        for (size_t i = 0; i < strlen(hex) / 2; i++) {
            unsigned int byte;
            sscanf(hex + 2 * i, "%2x", &byte);
            data[i] = (uint8_t)byte;
        }
        size_t t = 0;
        while (strcmp(types[t].name, name) != 0) {
            t++;
        }
        const lf_modulation_t *m = &types[t].mod;
        uint32_t blks[8] = {0};
        assert((types[t].blocks(data, blks) - 1) * 32 == m->frame_bits);
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        for (int i = 0; i < m->frame_bits / 8; i++) {
            frame[i] = (uint8_t)(blks[1 + i / 4] >> (24 - 8 * (i % 4)));
        }
        static nrf_pwm_values_wave_form_t v[1024];
        lf_wave_t w = {.v = v, .cap = 1024, .ticks_per_cycle = lf_wave_ticks_per_cycle(m, false), .psk_periods = 1};
        assert(lf_wave_render(m, frame, &w));
        printf("%u %u %d ", w.n, w.repeats, 125 * w.ticks_per_cycle);
        for (uint16_t i = 0; i < w.n; i++) {
            printf("%04x%04x%04x%04x", v[i].channel_0, v[i].channel_1, v[i].channel_2, v[i].counter_top);
        }
        printf("\n");
    }
    return 0;
}
"""

ALL_DESCRIPTIONS = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "lf_host_wave.h"

#define CAP 8192
static nrf_pwm_values_wave_form_t v[CAP];
static nrf_pwm_values_wave_form_t v2[CAP];

static uint32_t next(void) {
    static uint32_t state = 1;
    state = state * 1103515245u + 12345u;
    return state >> 16;
}

static bool render(const lf_modulation_t *m, const uint8_t *frame, lf_wave_t *w, uint8_t psk_periods) {
    *w = (lf_wave_t) {.v = v, .cap = CAP, .ticks_per_cycle = lf_wave_ticks_per_cycle(m, false), .psk_periods = psk_periods};
    return lf_wave_render(m, frame, w);
}

int main(void) {
    static const uint8_t rates[] = {8, 16, 32, 40, 50, 64, 100, 128};
    static const uint16_t lengths[] = {1, 7, 64, 96, 128, 224};
    static const uint8_t divs[][2] = {{8, 10}, {10, 8}, {8, 5}, {5, 8}};
    uint32_t checked = 0;

    for (size_t r = 0; r < sizeof(rates); r++) {
        for (size_t l = 0; l < sizeof(lengths) / sizeof(lengths[0]); l++) {
            for (int invert = 0; invert < 2; invert++) {
                for (int round = 0; round < 8; round++) {
                    uint8_t frame[LF_FRAME_MAX_BYTES];
                    for (size_t i = 0; i < sizeof(frame); i++) {
                        frame[i] = round == 0 ? 0x00 : round == 1 ? 0xFF : (uint8_t)next();
                    }
                    lf_wave_t w;
                    lf_modulation_t m = {
                        .bit_cycles = rates[r], .frame_bits = lengths[l], .flags = invert ? LF_MODF_INVERT : 0,
                    };

                    m.modulation = LF_MODULATION_ASK;
                    for (m.coding = LF_ASK_NRZ; m.coding <= LF_ASK_BIPHASE; m.coding++) {
                        // Biphase needs LF_MODF_TWICE
                        lf_modulation_t twice = m;
                        twice.flags |= LF_MODF_TWICE;
                        assert(render(&twice, frame, &w, 1));
                        assert(lf_host_wave_matches(&twice, &w, frame));
                        assert(lf_host_wave_ticks(&w) == 2u * m.frame_bits * m.bit_cycles);
                        checked++;
                    }

                    // Manchester has the terminator without LF_MODF_INVERT, NRZ with it
                    {
                        lf_modulation_t terminated = m;
                        terminated.coding = invert ? LF_ASK_NRZ : LF_ASK_MANCHESTER;
                        terminated.flags |= LF_MODF_TERMINATOR;
                        assert(render(&terminated, frame, &w, 1));
                        assert(w.n == m.frame_bits + LF_TERMINATOR_BITS);
                        assert(lf_host_wave_matches(&terminated, &w, frame));
                        checked++;
                    }

                    // An FSK bit needs at least two periods for its middle to be clear
                    m.modulation = LF_MODULATION_FSK;
                    m.coding = 0;
                    for (size_t d = 0; d < 4 && rates[r] >= 32; d++) {
                        m.sub_div_0 = divs[d][0];
                        m.sub_div_1 = divs[d][1];
                        assert(render(&m, frame, &w, 1));
                        assert(lf_host_wave_matches(&m, &w, frame));
                        // The nearest rule keeps the frame within half a period of its true length
                        const int32_t off = (int32_t)lf_host_wave_ticks(&w) - m.frame_bits * m.bit_cycles;
                        assert(2 * off <= 10 && 2 * off >= -10);
                        lf_modulation_t terminated = m;
                        terminated.flags |= LF_MODF_TERMINATOR;
                        const int32_t frame_ticks = (int32_t)lf_host_wave_ticks(&w);
                        assert(render(&terminated, frame, &w, false));
                        assert(lf_host_wave_matches(&terminated, &w, frame));
                        assert((int32_t)lf_host_wave_ticks(&w) == frame_ticks + LF_TERMINATOR_BITS * m.bit_cycles);
                        checked += 2;
                    }

                    m.modulation = LF_MODULATION_PSK;
                    m.sub_div_1 = 0;
                    m.flags |= LF_MODF_TWICE;
                    for (m.coding = LF_PSK_1; m.coding <= LF_PSK_3; m.coding++) {
                        for (m.sub_div_0 = 2; m.sub_div_0 <= 8; m.sub_div_0 *= 2) {
                            if (m.bit_cycles % m.sub_div_0) {
                                assert(!render(&m, frame, &w, 0));
                                continue;
                            }
                            assert(render(&m, frame, &w, 0));
                            assert(w.n == 2 * m.frame_bits && w.repeats == m.bit_cycles / m.sub_div_0 - 1);
                            assert(lf_host_wave_ticks(&w) == 16u * m.frame_bits * m.bit_cycles);
                            assert(lf_host_wave_matches(&m, &w, frame));
                            checked++;
                            // One entry per period gives the same levels
                            lf_wave_t full = {.v = v2, .cap = CAP, .ticks_per_cycle = 8, .psk_periods = 1};
                            if (lf_wave_render(&m, frame, &full)) {
                                assert(full.repeats == 0);
                                assert(lf_host_wave_ticks(&full) == lf_host_wave_ticks(&w));
                                uint8_t *a = lf_host_wave_levels(&w);
                                uint8_t *b = lf_host_wave_levels(&full);
                                assert(memcmp(a, b, lf_host_wave_ticks(&w)) == 0);
                                free(a);
                                free(b);
                            }
                        }
                    }
                }
            }
        }
    }
    printf("%u\n", checked);
    return 0;
}
"""

REJECTED = r"""
#include <assert.h>
#include <string.h>

#include "lf_host_wave.h"

static nrf_pwm_values_wave_form_t v[65];
static const uint8_t frame[LF_FRAME_MAX_BYTES + 1] = {0x80};

static bool render(lf_modulation_t m, uint16_t cap) {
    lf_wave_t w = {.v = v, .cap = cap, .ticks_per_cycle = 1, .psk_periods = 1};
    memset(v, 0x5A, sizeof(v));
    const bool ok = lf_wave_render(&m, frame, &w);
    assert(w.n <= cap);
    assert(v[cap].counter_top == 0x5A5A);  // nothing past the end
    return ok;
}

int main(void) {
    const lf_modulation_t ask = {.modulation = LF_MODULATION_ASK, .coding = LF_ASK_MANCHESTER, .bit_cycles = 64, .frame_bits = 64};
    const lf_modulation_t fsk = {.modulation = LF_MODULATION_FSK, .bit_cycles = 50, .sub_div_0 = 8, .sub_div_1 = 10, .frame_bits = 8};
    const lf_modulation_t psk = {.modulation = LF_MODULATION_PSK, .coding = LF_PSK_1, .bit_cycles = 32, .sub_div_0 = 4, .frame_bits = 8};
    lf_modulation_t m;

    assert(render(ask, 64));
    assert(render(fsk, 64));
    assert(render(psk, 64));

    assert(!render(ask, 63));
    assert(!render(fsk, 47));
    assert(!render(psk, 63));

    m = ask, m.modulation = 0;
    assert(!render(m, 64));
    m = ask, m.coding = 3;
    assert(!render(m, 64));
    m = ask, m.frame_bits = 0;
    assert(!render(m, 64));
    m = ask, m.frame_bits = LF_FRAME_MAX_BITS + 1;
    assert(!render(m, 64));
    m = ask, m.bit_cycles = 0;
    assert(!render(m, 64));
    m = ask, m.bit_cycles = 33;
    assert(!render(m, 64));
    m = ask, m.bit_cycles = 2;  // counter_top below the PWM's minimum
    assert(!render(m, 64));
    m = ask, m.flags = LF_MODF_TERMINATOR;
    assert(!render(m, 64));  // four entries too many
    m.frame_bits = 60;
    assert(render(m, 64));
    m.flags = LF_MODF_TERMINATOR | LF_MODF_TWICE;
    m.frame_bits = 8;
    assert(!render(m, 64));
    m.flags = LF_MODF_TERMINATOR | LF_MODF_INVERT;
    assert(!render(m, 64));
    m.flags = LF_MODF_TERMINATOR, m.coding = LF_ASK_BIPHASE;
    assert(!render(m, 64));
    m = ask, m.flags = LF_MODF_TERMINATOR, m.coding = LF_ASK_NRZ, m.frame_bits = 8;
    assert(!render(m, 64));
    m.flags |= LF_MODF_INVERT;
    assert(render(m, 64));
    m = fsk, m.flags = LF_MODF_TERMINATOR;
    assert(render(m, 64));
    assert(!render(m, 11));  // one entry short of the terminator
    m.flags |= LF_MODF_TWICE;
    assert(!render(m, 64));
    m = fsk, m.flags = LF_MODF_TERMINATOR, m.bit_cycles = 4, m.sub_div_0 = 4;  // no whole fc/10 period in the terminator
    assert(!render(m, 64));
    m = psk, m.flags = LF_MODF_TERMINATOR;
    assert(!render(m, 64));
    m = fsk, m.sub_div_0 = 0;
    assert(!render(m, 64));
    m = fsk, m.sub_div_1 = 0;
    assert(!render(m, 64));
    // Bits shorter than half a subcarrier period
    m = fsk, m.bit_cycles = 4, m.sub_div_0 = 10, m.flags = LF_MODF_FSK_EDGE_SET(LF_FSK_FIXED);
    assert(!render(m, 64));
    m.flags = 0;
    assert(!render(m, 64));
    m = psk, m.coding = 0;
    assert(!render(m, 64));
    m = psk, m.coding = 4;
    assert(!render(m, 64));
    m = psk, m.sub_div_0 = 0;
    assert(!render(m, 64));
    m = psk, m.sub_div_0 = 5;
    assert(!render(m, 64));

    // A bit boundary halfway between two period edges: the nearest rule takes the first
    static const uint8_t zero[1] = {0};
    const lf_modulation_t tie = {.modulation = LF_MODULATION_FSK, .bit_cycles = 100, .sub_div_0 = 8, .sub_div_1 = 10, .frame_bits = 1};
    lf_wave_t tie_wave = {.v = v, .cap = 64, .ticks_per_cycle = 1};
    assert(lf_wave_render(&tie, zero, &tie_wave) && tie_wave.n == 12);

    // LF_FSK_FIXED rounds the periods in a bit: 64 / 8 = 8 for a 0, and 64 / 11 = 5.8, so 6, for a 1
    static const uint8_t one[1] = {0x80};
    const lf_modulation_t fixed = {
        .modulation = LF_MODULATION_FSK, .bit_cycles = 64, .sub_div_0 = 8, .sub_div_1 = 11,
        .flags = LF_MODF_FSK_EDGE_SET(LF_FSK_FIXED), .frame_bits = 2,
    };
    lf_wave_t fixed_wave = {.v = v, .cap = 64, .ticks_per_cycle = 1};
    assert(lf_wave_render(&fixed, one, &fixed_wave) && fixed_wave.n == 6 + 8);
    for (int i = 0; i < 14; i++) {
        assert(v[i].counter_top == (i < 6 ? 11 : 8) && v[i].channel_0 == (i < 6 ? 5 : 4));
    }

    // LF_FSK_WHOLE_FRAME: every frame that ends in two 1 bits lasts its nominal time. One that ends in a 0 is LF_FSK_NEAREST's.
    for (unsigned int bits = 0; bits < 1 << 16; bits++) {
        const uint8_t frame[2] = {(uint8_t)(bits >> 8), (uint8_t)bits};
        lf_modulation_t whole = {
            .modulation = LF_MODULATION_FSK, .bit_cycles = 64, .sub_div_0 = 8, .sub_div_1 = 10,
            .flags = LF_MODF_FSK_EDGE_SET(LF_FSK_WHOLE_FRAME), .frame_bits = 16,
        };
        static nrf_pwm_values_wave_form_t v2[2][256];
        lf_wave_t a = {.v = v2[0], .cap = 256, .ticks_per_cycle = 1};
        lf_wave_t b = {.v = v2[1], .cap = 256, .ticks_per_cycle = 1};
        assert(lf_wave_render(&whole, frame, &a));
        whole.flags = LF_MODF_FSK_EDGE_SET(LF_FSK_NEAREST);
        assert(lf_wave_render(&whole, frame, &b));
        if ((bits & 3) == 3) {
            assert(a.ticks == 16 * 64 && a.longest <= 11 && (a.n == b.n || a.n + 1 == b.n));
        } else if (!(bits & 1)) {
            assert(a.n == b.n && a.ticks == b.ticks && memcmp(v2[0], v2[1], a.n * sizeof(v2[0][0])) == 0);
        }
    }

    // The check that type tests use notices a frame whose repeat starts at the wrong level
    lf_modulation_t biphase = {.modulation = LF_MODULATION_ASK, .coding = LF_ASK_BIPHASE, .bit_cycles = 64, .frame_bits = 8};
    lf_wave_t w = {.v = v, .cap = 64, .ticks_per_cycle = 1};
    assert(lf_wave_render(&biphase, frame, &w));
    assert(!lf_host_wave_matches(&biphase, &w, frame));
    biphase.flags = LF_MODF_TWICE;
    assert(lf_wave_render(&biphase, frame, &w));
    assert(lf_host_wave_matches(&biphase, &w, frame));
    return 0;
}
"""

CARRIER_134 = r"""
#include <assert.h>
#include <string.h>

#include "lf_host_wave.h"

#define CAP 8192
static nrf_pwm_values_wave_form_t v[CAP];
static nrf_pwm_values_wave_form_t v2[CAP];

int main(void) {
    const uint8_t frame[LF_FRAME_MAX_BYTES] = {0x00, 0xFF, 0x5A, 0xC3, 0x19, 0x7E, 0x80, 0x01, 0xA7, 0x33, 0x0F, 0x55};
    const lf_modulation_t mods[] = {
        {LF_MODULATION_ASK, LF_ASK_BIPHASE, 32, 0, 0, LF_MODF_INVERT | LF_MODF_TWICE, 96},
        {LF_MODULATION_ASK, LF_ASK_MANCHESTER, 32, 0, 0, LF_MODF_TERMINATOR, 96},
        {LF_MODULATION_ASK, LF_ASK_NRZ, 255, 0, 0, 0, 96},
        {LF_MODULATION_FSK, 0, 50, 8, 10, 0, 96},
        {LF_MODULATION_PSK, LF_PSK_1, 32, 2, 0, 0, 96},
    };
    for (size_t i = 0; i < sizeof(mods) / sizeof(mods[0]); i++) {
        // The same card at 125 kHz, with a tick for every half carrier cycle
        lf_wave_t slow = {.v = v, .cap = CAP, .ticks_per_cycle = 2, .psk_periods = 1};
        assert(lf_wave_render(&mods[i], frame, &slow));

        lf_modulation_t fast = mods[i];
        fast.flags |= LF_MODF_CARRIER_134;
        lf_wave_t w = {.v = v2, .cap = CAP, .ticks_per_cycle = lf_wave_ticks_per_cycle(&fast, false)};
        assert(w.ticks_per_cycle == LF_TICKS_PER_CYCLE_134);
        assert(lf_wave_render(&fast, frame, &w));
        assert(lf_host_wave_matches(&fast, &w, frame));

        const uint32_t half_cycles = lf_host_wave_ticks(&slow);
        assert(lf_host_wave_ticks(&w) == half_cycles / 2 * LF_TICKS_PER_CYCLE_134);
        uint8_t *a = lf_host_wave_levels(&slow);
        uint8_t *b = lf_host_wave_levels(&w);
        for (uint32_t t = 0; t < half_cycles; t++) {
            assert(a[t] == b[(2 * t + 1) * LF_TICKS_PER_CYCLE_134 / 4]);
        }
        free(a);
        free(b);
    }
    // FDX-B's bit: 238 us, in ticks of 16 MHz
    lf_wave_t w = {.v = v, .cap = CAP, .ticks_per_cycle = LF_TICKS_PER_CYCLE_134};
    assert(lf_wave_render(&mods[0], frame, &w) && w.v[0].counter_top == 119 * 16);
    return 0;
}
"""

MODULATORS = ("utils/lf_modulation.c",)


class TestModulators(unittest.TestCase):
    def test_existing_types(self):
        """The shared modulators write what each type's own modulator writes."""
        table = "\n".join(
            f'    {{"{name}", {name}_blocks, {{{DESCRIPTIONS[name]}}}}},'
            for name, _, _ in TYPES
        )
        lines = []
        for name, _, size in TYPES:
            lines += [f"{name} {data.hex()}" for data in make_inputs(name, size)]
        output = compile_and_run(
            EXISTING_TYPES.replace("@TYPES@", table),
            sources=SOURCES,
            cflags=PROTOCOL_CFLAGS,
            stdin="\n".join(lines) + "\n",
        ).splitlines()
        self.assertEqual(len(lines), len(output))
        for name, _, _ in TYPES:
            with self.subTest(type=name):
                golden = json.loads((GOLDEN / f"lf_wave_{name}.json").read_text())
                rendered = [o for o, i in zip(output, lines) if i.split()[0] == name]
                self.assertEqual(len(golden), len(rendered))
                for expected, line in zip(golden, rendered):
                    entries, repeats, khz, values = line.split()
                    digest = hashlib.sha256(bytes.fromhex(values)).hexdigest()
                    self.assertEqual(
                        expected,
                        {
                            "entries": int(entries),
                            "repeats": int(repeats),
                            "clock_khz": int(khz),
                            "sha256": digest,
                        },
                    )

    def test_all_descriptions(self):
        """Every coding, rate and frame length carries the frame it was given."""
        checked = compile_and_run(ALL_DESCRIPTIONS, sources=MODULATORS)
        self.assertGreater(int(checked), 3000)

    def test_134_khz(self):
        """LF_MODF_CARRIER_134 only shortens every carrier cycle."""
        compile_and_run(CARRIER_134, sources=MODULATORS)

    def test_rejected(self):
        compile_and_run(REJECTED, sources=MODULATORS)


if __name__ == "__main__":
    unittest.main()
