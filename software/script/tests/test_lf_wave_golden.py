#!/usr/bin/env python3
"""
Compare the emulation waveform of every LF type with the recorded one.

A golden file holds, for 64 fixed inputs, the waveform's length, its PWM base clock and a hash of its entries. The PWM
plays each entry repeats + 1 times, so the test first writes each entry out that often. "repeats" in a golden file is
therefore always 0. The PWM skips the repeats of the last entry of a burst, and the test doesn't cover that. The inputs
are made up. After a deliberate waveform change, run this file with --update and commit the result.
"""

import hashlib
import json
import sys
import unittest
from pathlib import Path

from lf_host import compile_and_run

GOLDEN = Path(__file__).resolve().parent / "golden"
INPUT_COUNT = 64
HIDPROX_FORMATS = 42
ENTRY_SIZE = 8  # bytes in a PWM entry

# name, slot type, bytes of slot data
TYPES = (
    ("em410x_64", "TAG_TYPE_EM410X", 5),
    ("em410x_electra", "TAG_TYPE_EM410X_ELECTRA", 13),
    ("viking", "TAG_TYPE_VIKING", 4),
    ("pac", "TAG_TYPE_PAC", 8),
    ("jablotron", "TAG_TYPE_JABLOTRON", 5),
    ("hidprox", "TAG_TYPE_HID_PROX", 13),
    ("ioprox", "TAG_TYPE_IOPROX", 16),
    ("paradox", "TAG_TYPE_PARADOX", 6),
    ("pyramid", "TAG_TYPE_FARPOINTE_PYRAMID", 16),
    ("indala", "TAG_TYPE_INDALA", 8),
    ("idteck", "TAG_TYPE_IDTECK", 8),
)

# The `protocol` that a slot emulates, where its name differs
PROTOCOL_NAMES = {"em410x_64": "em410x"}

SOURCES = (
    "protocols/em410x.c",
    "protocols/hidprox.c",
    "protocols/idteck.c",
    "protocols/indala.c",
    "protocols/ioprox.c",
    "protocols/jablotron.c",
    "protocols/lf_protocol.c",
    "protocols/pac.c",
    "protocols/paradox.c",
    "protocols/pyramid.c",
    "protocols/viking.c",
    "protocols/wiegand.c",
    "../../hex_utils.c",
    "../../parity.c",
    "utils/circular_buffer.c",
    "utils/diphase.c",
    "utils/fskdemod.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
    "utils/manchester.c",
)

# The firmware build doesn't turn these warnings on, and the protocol files raise them
PROTOCOL_CFLAGS = ("-Wno-unused-parameter", "-Wno-sign-compare")

# Reads "<type> <data as hex>" lines from stdin. Prints "<entries> <repeats> <clock in kHz> <entries as hex>" for each.
HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "protocols/em410x.h"
#include "protocols/hidprox.h"
#include "protocols/idteck.h"
#include "protocols/indala.h"
#include "protocols/ioprox.h"
#include "protocols/jablotron.h"
#include "protocols/pac.h"
#include "protocols/paradox.h"
#include "protocols/pyramid.h"
#include "protocols/viking.h"

static const struct {
    const char *name;
    const protocol *p;
    tag_specific_type_t slot_type;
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
        const protocol *p = types[t].p;
        const nrf_pwm_sequence_t *seq;
        int khz;
        if (p->encode != NULL) {
            uint8_t ticks_per_cycle;
            seq = lf_protocol_load(p, data, &ticks_per_cycle);
            khz = 125 * ticks_per_cycle;
            if (p->tag_type != types[t].slot_type) {
                return 1;
            }
        } else {
            void *codec = p->alloc();
            seq = p->modulator(codec, data);
            p->free(codec);
            khz = 125;
        }
        printf("%u %u %d ", seq->length / 4u, (unsigned)seq->repeats, khz);
        for (size_t i = 0; i < seq->length / 4u; i++) {
            const nrf_pwm_values_wave_form_t *v = &seq->values.p_wave_form[i];
            printf("%04x%04x%04x%04x", v->channel_0, v->channel_1, v->channel_2, v->counter_top);
        }
        printf("\n");
    }
    return 0;
}
"""


def make_inputs(name, size):
    """All zeros, all ones, two alternating patterns, then bytes from a hash."""
    inputs = [bytes([value] * size) for value in (0x00, 0xFF, 0x55, 0xAA)]
    for i in range(INPUT_COUNT - len(inputs)):
        inputs.append(hashlib.sha256(f"{name} {i}".encode()).digest()[:size])
    if name == "hidprox":
        # Byte 0 is the card format. Small field values are valid in most formats. An invalid card gives an empty frame.
        inputs = [
            bytes([1 + i % HIDPROX_FORMATS, 0, 0, 0, data[4], 0, 0, 0, *data[8:10]])
            + bytes(3)
            for i, data in enumerate(inputs)
        ]
    return inputs


def render_all():
    """Return {type name: [waveform summary for each input]}."""
    table = "\n".join(
        f'    {{"{name}", &{PROTOCOL_NAMES.get(name, name)}, {tag}}},'
        for name, tag, _ in TYPES
    )
    lines = []
    for name, _, size in TYPES:
        lines += [f"{name} {data.hex()}" for data in make_inputs(name, size)]
    output = compile_and_run(
        HARNESS.replace("@TYPES@", table),
        sources=SOURCES,
        cflags=PROTOCOL_CFLAGS,
        stdin="\n".join(lines) + "\n",
    ).splitlines()
    result = {name: [] for name, _, _ in TYPES}
    if len(output) != len(lines):
        raise RuntimeError(f"{len(lines)} inputs gave {len(output)} waveforms")
    for line, rendered in zip(lines, output):
        entries, repeats, khz, values = rendered.split()
        plays = int(repeats) + 1
        entry_bytes = bytes.fromhex(values)
        played = b"".join(
            entry_bytes[i : i + ENTRY_SIZE] * plays
            for i in range(0, len(entry_bytes), ENTRY_SIZE)
        )
        result[line.split()[0]].append(
            {
                "entries": int(entries) * plays,
                "repeats": 0,
                "clock_khz": int(khz),
                "sha256": hashlib.sha256(played).hexdigest(),
            }
        )
    return result


class TestWaveGolden(unittest.TestCase):
    def test_waveforms_match_golden(self):
        rendered = render_all()
        for name, _, _ in TYPES:
            with self.subTest(type=name):
                golden = json.loads((GOLDEN / f"lf_wave_{name}.json").read_text())
                self.assertEqual(INPUT_COUNT, len(golden))
                self.assertEqual(golden, rendered[name])


if __name__ == "__main__":
    if "--update" in sys.argv:
        for type_name, waves in render_all().items():
            text = "[\n" + ",\n".join(json.dumps(w) for w in waves) + "\n]\n"
            (GOLDEN / f"lf_wave_{type_name}.json").write_text(text)
    else:
        unittest.main()
