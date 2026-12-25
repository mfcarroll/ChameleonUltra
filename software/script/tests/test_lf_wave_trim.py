#!/usr/bin/env python3
"""
Host tests for waveforms whose length is trimmed to a reader's carrier.

They compare lf_protocol_render() with the waveform that the firmware plays without a trim, for every type in the golden
files, every thin codec in lf_protocol_list.h and a set of raw records.
"""

import hashlib
import json
import random
import re
import unittest

from lf_host import LF, compile_and_run
from test_lf_modulators import DESCRIPTIONS, EXISTING_TYPES
from test_lf_wave_golden import GOLDEN, PROTOCOL_CFLAGS, SOURCES, TYPES, make_inputs

THIN_SOURCES = (
    "protocols/lf_protocol_registry.c",
    *(f"protocols/thin/{p.name}" for p in sorted(LF.glob("protocols/thin/*.c"))),
)
ALL_SOURCES = tuple(s for s in (*SOURCES, *THIN_SOURCES) if (LF / s).exists())

# Reads one card from a line of standard input: "golden <type> <data as hex>" for a type in the golden files, or "thin
# <type> <data as hex>" for a thin codec.
CARDS = (
    EXISTING_TYPES[: EXISTING_TYPES.index("int main(void)")].replace(
        "@TYPES@",
        "\n".join(
            f'    {{"{name}", {name}_blocks, {{{DESCRIPTIONS[name]}}}}},'
            for name, _, _ in TYPES
        ),
    )
    + r"""
#include <math.h>
#include <stdlib.h>
#include "utils/lf_wave.h"

#define LF_PROTOCOL(name) extern const protocol name;
#include "protocols/lf_protocol_list.h"
#undef LF_PROTOCOL
static const struct {
    const char *name;
    const protocol *p;
} thin_types[] = {
#define LF_PROTOCOL(name) {#name, &name},
#include "protocols/lf_protocol_list.h"
#undef LF_PROTOCOL
};

// The card on the current line
static char card_name[32];
static bool card_is_golden;
static uint8_t card_data[LF_PROTOCOL_DATA_MAX];
static lf_modulation_t card_mod;
static uint8_t card_frame[LF_FRAME_MAX_BYTES];
static const protocol *card_protocol;

// The types in the golden files that aren't thin codecs become one here
static bool golden_describe(const uint8_t *data, lf_modulation_t *m) {
    (void)data;
    *m = card_mod;
    return true;
}
static bool golden_encode(const uint8_t *data, uint8_t *frame) {
    memcpy(frame, data, LF_FRAME_MAX_BYTES);
    return true;
}
static const protocol golden_protocol = {
    .data_size = LF_FRAME_MAX_BYTES, .describe = golden_describe, .encode = golden_encode,
};

static bool next_card(void) {
    char kind[16];
    char hex[2 * LF_PROTOCOL_DATA_MAX + 1];
    if (scanf("%15s %31s %80s", kind, card_name, hex) != 3) {
        return false;
    }
    memset(card_data, 0, sizeof(card_data));
    memset(card_frame, 0, sizeof(card_frame));
    for (size_t i = 0; i < strlen(hex) / 2; i++) {
        unsigned int byte;
        sscanf(hex + 2 * i, "%2x", &byte);
        card_data[i] = (uint8_t)byte;
    }
    card_is_golden = strcmp(kind, "golden") == 0;
    size_t t = 0;
    if (card_is_golden) {
        while (strcmp(types[t].name, card_name) != 0) {
            t++;
        }
        card_mod = types[t].mod;
        uint32_t blks[8] = {0};
        assert((types[t].blocks(card_data, blks) - 1) * 32 == card_mod.frame_bits);
        for (int i = 0; i < card_mod.frame_bits / 8; i++) {
            card_frame[i] = (uint8_t)(blks[1 + i / 4] >> (24 - 8 * (i % 4)));
        }
        memcpy(card_data, card_frame, sizeof(card_frame));
        card_protocol = &golden_protocol;
    } else {
        while (strcmp(thin_types[t].name, card_name) != 0) {
            t++;
        }
        card_protocol = thin_types[t].p;
        card_mod = card_protocol->mod;
        if (lf_protocol_valid(card_protocol, card_data)) {
            assert(card_protocol->describe == NULL || card_protocol->describe(card_data, &card_mod));
            assert(card_protocol->encode(card_data, card_frame));
        }
    }
    return true;
}

// When the output changes, in ticks, and the output at the start
#define MAX_EDGES (1 << 17)
typedef struct {
    uint32_t at[MAX_EDGES];
    uint32_t n;
    uint32_t ticks;
    bool first;
    bool level;
} edges_t;

static void add_level(edges_t *e, bool level, uint32_t ticks) {
    if (ticks == 0) {
        return;
    }
    if (e->ticks == 0) {
        e->first = level;
    } else if (level != e->level) {
        assert(e->n < MAX_EDGES);
        e->at[e->n++] = e->ticks;
    }
    e->level = level;
    e->ticks += ticks;
}

// Adds what the PWM plays for a sequence: channel_0's low bits are the tick where the output changes
static void add_sequence(edges_t *e, const nrf_pwm_values_wave_form_t *v, uint32_t entries, uint32_t repeats) {
    for (uint32_t i = 0; i < entries; i++) {
        const uint16_t top = v[i].counter_top;
        const uint16_t compare = v[i].channel_0 & 0x7FFF;
        const bool inverted = v[i].channel_0 >> 15;
        const uint16_t change = compare < top ? compare : top;
        for (uint32_t play = 0; play <= repeats; play++) {
            add_level(e, !inverted, change);
            add_level(e, inverted, top - change);
        }
    }
}

static void read_edges(edges_t *e, const nrf_pwm_sequence_t *seq) {
    e->n = 0;
    e->ticks = 0;
    add_sequence(e, seq->values.p_wave_form, seq->length / 4, seq->repeats);
}
"""
)

RENDER = r"""
// Every period of 448 bits at 254 cycles
#define PLAIN_MAX (57344)
static edges_t stock, nominal, trimmed, parts;
static nrf_pwm_values_wave_form_t plain[PLAIN_MAX];
static double worst_edge;
static int32_t clamped;
static uint8_t got_ticks;

static lf_wave_t direct(uint8_t ticks_per_cycle, uint8_t psk_periods) {
    lf_wave_t w = {.v = plain, .cap = PLAIN_MAX, .ticks_per_cycle = ticks_per_cycle, .psk_periods = psk_periods};
    assert(lf_wave_render(&card_mod, card_frame, &w));
    return w;
}

// The kind of an entry's compare value: always low, always high, or a change in the middle
static int kind(const nrf_pwm_values_wave_form_t *v) {
    const uint16_t compare = v->channel_0 & 0x7FFF;
    // The edge of an odd FSK period is half a carrier cycle in front of the middle
    assert(compare == 0 || (compare >= v->counter_top / 3 && compare <= v->counter_top / 2) || compare == v->counter_top + 1);
    return compare == 0 ? 0 : compare > v->counter_top ? 2 : 1;
}

static void check_trim(int32_t ppm10, const lf_wave_t *w, uint8_t ticks_per_cycle) {
    uint8_t got;
    const nrf_pwm_sequence_t *seq = lf_protocol_render(ppm10, &got);
    assert(seq != NULL && got == ticks_per_cycle);
    const uint16_t entries = seq->length / 4;
    const uint32_t plays = seq->repeats + 1;
    const nrf_pwm_values_wave_form_t *v = seq->values.p_wave_form;

    // A bit that is one entry on its own becomes `plays` entries
    const bool one_entry = w->n == 1 && w->repeats > 0;
    assert(one_entry ? entries == w->repeats + 1 && plays == 1 : entries == w->n && plays == w->repeats + 1u);
    for (uint16_t i = 0; i < entries; i++) {
        assert(v[i].counter_top >= 3 && v[i].counter_top <= 32766);
        const nrf_pwm_values_wave_form_t *from = &plain[one_entry ? 0 : i];
        assert(kind(&v[i]) == kind(from) && ((v[i].channel_0 ^ from->channel_0) & 0x8000) == 0);
    }

    const int32_t trim = lf_wave_trim_ticks(&card_mod, w, ppm10);
    read_edges(&trimmed, seq);
    assert(trimmed.ticks == nominal.ticks - trim);
    assert(trim % (w->repeats + 1) == 0);
    // The frame lasts as many of the reader's cycles as the card needs, to half a step
    const double hz = (card_mod.flags & LF_MODF_CARRIER_134) ? 134200 : 125000;
    const double x = ppm10 > 320000 ? 0.032 : ppm10 < -320000 ? -0.032 : ppm10 * 1e-7;
    const double ideal = (double)(nominal.ticks / ticks_per_cycle) * 16e6 / (hz * (1 + x));
    if (fabs(trimmed.ticks - ideal) > (w->repeats + 1) / 2.0 + 1e-3) {
        // Only an entry near counter_top's limit, or a waveform too long for the 32-bit remainder, stops the trim short
        const uint64_t next = llabs((long long)trim) + w->repeats + 1;
        const uint64_t limit = trim < 0 ? (32766ull - w->longest) * w->ticks / w->longest : UINT64_MAX;
        assert(fabs(trimmed.ticks - (double)nominal.ticks) < fabs(ideal - nominal.ticks));
        assert(next > limit || next * w->longest + w->ticks > UINT32_MAX);
        clamped++;
    }

    // An entry's edges are off by up to half a tick at its ends, for each play, and by another half in the middle.
    // An odd nominal counter_top adds a little in the middle.
    const double limit = plays / 2.0 + 0.52;
    assert(trimmed.n == nominal.n && trimmed.first == nominal.first);
    for (uint32_t i = 0; i < nominal.n; i++) {
        const double off = fabs(trimmed.at[i] - (double)nominal.at[i] * trimmed.ticks / nominal.ticks);
        assert(off <= limit);
        if (plays == 1 && off > worst_edge) {
            worst_edge = off;
        }
    }

    // What a burst plays: every entry but the last with repeats, then the last one written out
    if (seq->repeats > 0) {
        const nrf_pwm_sequence_t *body = lf_wave_body();
        const nrf_pwm_sequence_t *last = lf_wave_last_entry();
        assert(last->repeats == 0 && entries + last->length / 4 <= LF_WAVE_MAX_ENTRIES);
        parts.n = parts.ticks = 0;
        add_sequence(&parts, body->values.p_wave_form, body->length / 4, body->repeats);
        add_sequence(&parts, last->values.p_wave_form, last->length / 4, 0);
        assert(parts.ticks == trimmed.ticks && parts.n == trimmed.n && parts.first == trimmed.first);
        assert(memcmp(parts.at, trimmed.at, parts.n * sizeof(parts.at[0])) == 0);
    }
}

int main(void) {
    static const int32_t ppm10[] = {0, 1, -1, 360, -360, 1086, -1086, 1500, -1500, 20900, 104000, -104480,
                                    320000, -320000, 400000, -400000};
    uint8_t ticks;
    assert(lf_protocol_render(0, &ticks) == NULL);
    uint32_t cards = 0;
    while (next_card()) {
        const nrf_pwm_sequence_t *seq = lf_protocol_load(card_protocol, card_data, &ticks);
        if (seq == NULL) {
            printf("%s invalid\n", card_name);
            continue;
        }
        cards++;
        read_edges(&stock, seq);
        // The waveform that slots play, with an entry per period, which is how the golden files hold PSK
        lf_wave_t w = direct(ticks, 1);
        printf("%s ", card_name);
        if (card_is_golden) {
            for (uint16_t i = 0; i < w.n; i++) {
                printf("%04x%04x%04x%04x", plain[i].channel_0, 0, 0, plain[i].counter_top);
            }
        } else {
            printf("ok");
        }
        printf("\n");

        // No trim at the new clock: the same waveform with more ticks
        const uint8_t fast = lf_wave_ticks_per_cycle(&card_mod, true);
        assert(fast == ((card_mod.flags & LF_MODF_CARRIER_134) ? 119 : 128));
        const uint8_t scale = fast / ticks;
        const lf_wave_t before = w;
        static nrf_pwm_values_wave_form_t slow[PLAIN_MAX];
        memcpy(slow, plain, sizeof(slow));
        w = direct(fast, 1);
        assert(w.n == before.n && w.ticks == before.ticks * scale);
        for (uint16_t i = 0; i < w.n; i++) {
            assert(plain[i].counter_top == slow[i].counter_top * scale && kind(&plain[i]) == kind(&slow[i]));
            assert(((plain[i].channel_0 ^ slow[i].channel_0) & 0x8000) == 0);
        }
        w = direct(fast, lf_wave_psk_periods(&card_mod, LF_WAVE_MAX_ENTRIES));
        assert(w.n <= LF_WAVE_MAX_ENTRIES);
        nominal.n = nominal.ticks = 0;
        add_sequence(&nominal, plain, w.n, w.repeats);
        assert(nominal.ticks == stock.ticks * scale && nominal.n == stock.n && nominal.first == stock.first);
        assert(w.ticks == nominal.ticks);
        for (uint32_t i = 0; i < nominal.n; i++) {
            // Every edge stays on its carrier cycle. A driven card with a period of 11 cycles depends on it.
            assert(nominal.at[i] == stock.at[i] * scale);
        }
        if (fast == LF_TICKS_PER_CYCLE_TRIM) {
            assert(lf_wave_trim_ticks(&card_mod, &w, 0) == 0);
        }
        for (size_t i = 0; i < sizeof(ppm10) / sizeof(ppm10[0]); i++) {
            check_trim(ppm10[i], &w, fast);
        }

        // Loading the card again brings back the waveform without a trim
        seq = lf_protocol_load(card_protocol, card_data, &got_ticks);
        read_edges(&trimmed, seq);
        assert(got_ticks == ticks && trimmed.n == stock.n && trimmed.ticks == stock.ticks);
        assert(memcmp(trimmed.at, stock.at, stock.n * sizeof(stock.at[0])) == 0);
    }

    // A load that fails leaves the card before it in place
    const uint8_t good[LF_FRAME_MAX_BYTES] = {0xA5, 0x3C};
    uint8_t bad[LF_FRAME_MAX_BYTES] = {0xFF};
    card_mod = (lf_modulation_t) {.modulation = LF_MODULATION_ASK, .coding = LF_ASK_MANCHESTER, .bit_cycles = 64, .frame_bits = 64};
    assert(lf_protocol_load(&golden_protocol, good, &ticks) != NULL);
    read_edges(&nominal, lf_protocol_render(1086, &ticks));
    card_mod.bit_cycles = 0;
    assert(lf_protocol_load(&golden_protocol, bad, &ticks) == NULL);
    read_edges(&trimmed, lf_protocol_render(1086, &ticks));
    assert(ticks == LF_TICKS_PER_CYCLE_TRIM && trimmed.n == nominal.n && trimmed.ticks == nominal.ticks);
    assert(memcmp(trimmed.at, nominal.at, nominal.n * sizeof(nominal.at[0])) == 0);

    printf("cards %u clamped %d edge %.3f\n", cards, clamped, worst_edge);
    return 0;
}
"""

FACTORY = r"""
int main(void) {
    for (size_t t = 0; t < sizeof(thin_types) / sizeof(thin_types[0]); t++) {
        printf("%s ", thin_types[t].name);
        for (size_t i = 0; i < thin_types[t].p->data_size; i++) {
            printf("%02x", thin_types[t].p->factory_data[i]);
        }
        printf("\n");
    }
    (void)next_card;
    (void)read_edges;
    return 0;
}
"""

LIMITS = r"""
#include <assert.h>
#include "utils/lf_modulation.h"
#include "utils/lf_wave.h"

int main(void) {
    const uint8_t frame[LF_FRAME_MAX_BYTES] = {0xA5, 0x01};
    lf_modulation_t m = {.modulation = LF_MODULATION_PSK, .coding = LF_PSK_1, .bit_cycles = 32, .sub_div_0 = 2, .frame_bits = 64};
    assert(lf_wave_psk_periods(&m, LF_WAVE_MAX_ENTRIES) == 1);
    m.frame_bits = 88;  // 1,408 entries
    assert(lf_wave_psk_periods(&m, LF_WAVE_MAX_ENTRIES) == 1);
    m.frame_bits = 96;
    assert(lf_wave_psk_periods(&m, LF_WAVE_MAX_ENTRIES) == 2);
    m.frame_bits = 176;  // 1,408 entries of 2 periods leave no room for the last entry's copies
    assert(lf_wave_psk_periods(&m, LF_WAVE_MAX_ENTRIES) == 4);
    m.sub_div_0 = 5;
    assert(lf_wave_psk_periods(&m, LF_WAVE_MAX_ENTRIES) == 0);
    m.sub_div_0 = 0;
    assert(lf_wave_psk_periods(&m, LF_WAVE_MAX_ENTRIES) == 0);

    m.sub_div_0 = 2;
    m.frame_bits = 64;
    static nrf_pwm_values_wave_form_t v[1024];
    lf_wave_t w = {.v = v, .cap = 1024, .ticks_per_cycle = 128, .psk_periods = 3};
    assert(!lf_wave_render(&m, frame, &w));
    w.psk_periods = 1;
    assert(lf_wave_render(&m, frame, &w) && w.ticks == 2048 * 128);
    // A trim without the nominal length, or as long as the waveform
    w.trim_ticks = 1;
    assert(!lf_wave_render(&m, frame, &w));
    w.nominal_ticks = w.trim_ticks = 2048 * 128;
    assert(!lf_wave_render(&m, frame, &w));
    w.trim_ticks = -w.trim_ticks;
    assert(!lf_wave_render(&m, frame, &w));
    w.trim_ticks = 28;
    assert(lf_wave_render(&m, frame, &w) && w.ticks == 2048 * 128 - 28);

    // A trim that the 32-bit remainder stops short is still a multiple of the plays
    m = (lf_modulation_t) {.modulation = LF_MODULATION_PSK, .coding = LF_PSK_1, .bit_cycles = 250, .sub_div_0 = 125};
    for (m.frame_bits = 200; m.frame_bits <= LF_FRAME_MAX_BITS; m.frame_bits++) {
        m.flags = LF_MODF_TWICE;
        w = (lf_wave_t) {.v = v, .cap = 1024, .ticks_per_cycle = 128};
        assert(lf_wave_render(&m, frame, &w) && w.repeats == 1);
        const int32_t trim = lf_wave_trim_ticks(&m, &w, LF_TRIM_MAX_PPM10);
        assert(trim > 0 && trim < 0.03 * w.ticks && trim % 2 == 0);
        w.nominal_ticks = w.ticks;
        w.trim_ticks = trim;
        assert(lf_wave_render(&m, frame, &w) && w.ticks == w.nominal_ticks - trim);
    }
    return 0;
}
"""

# Counts the branches that the modulators take, with the compiler's coverage calls
WORK = r"""
#include <assert.h>
#include <stdio.h>
#include "utils/lf_modulation.h"

#ifndef __clang__
__attribute__((no_sanitize_coverage))
#endif
void __sanitizer_cov_trace_pc(void);
static uint32_t steps;
void __sanitizer_cov_trace_pc(void) {
    steps++;
}

int main(void) {
    static nrf_pwm_values_wave_form_t v[2 * LF_FRAME_MAX_BITS];
    const uint8_t frame[LF_FRAME_MAX_BYTES] = {0xA5, 0x3C};
    // The longest raw cards: 224 bits, written twice
    static const uint8_t rates[] = {128, 247, 255};
    for (size_t r = 0; r < sizeof(rates); r++) {
        const lf_modulation_t m = {
            .modulation = LF_MODULATION_ASK, .coding = LF_ASK_NRZ, .bit_cycles = rates[r], .flags = LF_MODF_TWICE,
            .frame_bits = LF_FRAME_MAX_BITS,
        };
        for (int32_t sign = -1; sign <= 1; sign += 2) {
            lf_wave_t w = {.v = v, .cap = 2 * LF_FRAME_MAX_BITS, .ticks_per_cycle = 128};
            assert(lf_wave_render(&m, frame, &w));
            const int32_t most = lf_wave_trim_ticks(&m, &w, sign * LF_TRIM_MAX_PPM10);
            const uint32_t nominal = w.nominal_ticks = w.ticks;

            w.trim_ticks = sign;
            steps = 0;
            assert(lf_wave_render(&m, frame, &w) && w.ticks == nominal - sign);
            const uint32_t smallest = steps;
            w.trim_ticks = most;
            steps = 0;
            assert(lf_wave_render(&m, frame, &w) && w.ticks == nominal - most);
            // A trim of any size takes the same few steps for each entry
            assert(smallest > w.n && steps <= smallest + 16 && steps <= 40 * w.n);
            printf("RF/%u: %d ticks, %u steps, %u with one tick\n", rates[r], most, steps, smallest);
        }
    }
    return 0;
}
"""


def thin_names():
    """The types that lf_protocol_list.h turns on"""
    text = (LF / "protocols" / "lf_protocol_list.h").read_text()
    return re.findall(r"^LF_PROTOCOL\((\w+)\)", text, re.MULTILINE)


def raw_record(modulation, coding, bit_cycles, div_0, div_1, flags, frame_bits, seed=1):
    """A slot's data for the general raw type, with a random frame"""
    frame = random.Random(seed).getrandbits(224) >> (224 - frame_bits)
    frame = (frame << (224 - frame_bits)).to_bytes(28, "big")
    return (
        bytes([1, 0, 0, 0, modulation, coding, bit_cycles, div_0, div_1, flags])
        + frame_bits.to_bytes(2, "little")
        + frame
    )


def raw_records():
    """Every kind of card, at the T5577's rates and at the longest bit, with and without the 134.2 kHz flag"""
    ask, fsk, psk = 1, 2, 3
    invert, twice, terminator, carrier_134 = 1, 2, 4, 8
    records = []
    for bits in (1, 32, 88, 96, 176, 224):
        for carrier in (0, carrier_134):
            for rate in (8, 16, 32, 40, 50, 64, 100, 128, 254, 255):
                for flags in (0, invert, twice):
                    flags |= carrier
                    records += [
                        raw_record(ask, c, rate, 0, 0, flags, bits) for c in range(3)
                    ]
                    records += [
                        raw_record(fsk, 0, rate, *div, flags | edge << 4, bits)
                        for div in ((8, 10), (10, 8), (5, 8))
                        for edge in range(3)
                    ]
                    records += [
                        raw_record(psk, c, rate, div, 0, flags, bits)
                        for c in (1, 2, 3)
                        for div in (2, 4, 8)
                    ]
                records.append(
                    raw_record(ask, 1, rate, 0, 0, terminator | carrier, bits)
                )
    return records


def golden_cards():
    return [
        f"golden {name} {data.hex()}"
        for name, _, size in TYPES
        for data in make_inputs(name, size)
    ]


def factory_data():
    """{type: the slot data of a new slot} for the thin codecs"""
    output = compile_and_run(
        CARDS + FACTORY, sources=ALL_SOURCES, cflags=PROTOCOL_CFLAGS
    )
    return {
        name: bytes.fromhex(data) for name, data in map(str.split, output.splitlines())
    }


def thin_cards():
    """Cards for the thin codecs. Some bytes aren't a valid card, and the harness reports those."""
    cards = []
    for name, factory in factory_data().items():
        inputs = make_inputs(name, len(factory))
        # Random bytes are rarely valid for a type with fixed bits, so also change one bit of a valid card
        inputs += [
            (int.from_bytes(factory, "big") ^ 1 << bit).to_bytes(len(factory), "big")
            for bit in range(0, 8 * len(factory), 3)
        ]
        cards += [f"thin {name} {data.hex()}" for data in (factory, *inputs)]
    return cards


class TestWaveTrim(unittest.TestCase):
    def test_render(self):
        cards = (
            golden_cards()
            + thin_cards()
            + [f"thin lf_raw {data.hex()}" for data in raw_records()]
        )
        *output, summary = compile_and_run(
            CARDS + RENDER,
            sources=ALL_SOURCES,
            cflags=(
                *PROTOCOL_CFLAGS,
                "-O1",
                "-fsanitize=address,undefined",
                # The types' T5577 writers shift bytes into an int's sign bit
                "-fno-sanitize=shift",
                "-fno-sanitize-recover=all",
            ),
            stdin="\n".join(cards) + "\n",
        ).splitlines()
        self.assertEqual(len(cards), len(output))
        # The waveforms that the trimmed ones were compared with are the golden ones
        for name, _, _ in TYPES:
            golden = json.loads((GOLDEN / f"lf_wave_{name}.json").read_text())
            waves = [
                line.split()[1]
                for card, line in zip(cards, output)
                if card.split()[:2] == ["golden", name]
            ]
            with self.subTest(type=name):
                self.assertEqual(
                    [g["sha256"] for g in golden],
                    [hashlib.sha256(bytes.fromhex(w)).hexdigest() for w in waves],
                )
        for name in thin_names():
            valid = [
                1
                for card, line in zip(cards, output)
                if card.split()[:2] == ["thin", name] and line.endswith("ok")
            ]
            with self.subTest(type=name):
                self.assertGreater(len(valid), 0)
        _, count, _, clamped, _, _ = summary.split()
        self.assertGreater(int(count), 2000)
        self.assertGreater(int(clamped), 0)

    def test_limits(self):
        compile_and_run(LIMITS, sources=("utils/lf_modulation.c", "utils/lf_wave.c"))

    def test_work_per_entry(self):
        """The number of steps per entry doesn't grow with the trim."""
        compile_and_run(
            WORK,
            sources=("utils/lf_modulation.c",),
            cflags=("-fsanitize-coverage=trace-pc",),
        )


if __name__ == "__main__":
    unittest.main()
