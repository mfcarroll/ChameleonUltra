#!/usr/bin/env python3
"""Host tests for the general raw LF type: the firmware codec and the client's T55x7 import."""

import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError
from lf_host import compile_and_run
from lf_protocols import lf_raw

SOURCES = (
    "protocols/thin/lf_raw.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)

# Reads records as hex. Prints "invalid", or the T5577 blocks, after it checks the waveform against the frame.
RECORDS = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"

extern const protocol lf_raw;

int main(void) {
    char hex[128];
    while (scanf("%127s", hex) == 1) {
        uint8_t data[LF_PROTOCOL_DATA_MAX] = {0};
        assert(strlen(hex) == 2 * lf_raw.data_size);
        for (size_t i = 0; i < lf_raw.data_size; i++) {
            unsigned int byte;
            sscanf(hex + 2 * i, "%2x", &byte);
            data[i] = (uint8_t)byte;
        }
        uint8_t ticks;
        const nrf_pwm_sequence_t *seq = lf_protocol_load(&lf_raw, data, &ticks);
        assert((seq != NULL) == lf_protocol_valid(&lf_raw, data));
        if (seq == NULL) {
            printf("invalid\n");
            continue;
        }
        lf_modulation_t mod;
        assert(lf_raw.describe(data, &mod));
        assert((ticks == LF_TICKS_PER_CYCLE_134) == (bool)(data[9] & LF_MODF_CARRIER_134));
        const lf_wave_t w = {
            .v = seq->values.p_wave_form, .n = seq->length / 4, .repeats = seq->repeats, .ticks_per_cycle = ticks,
        };
        // Below two periods per bit, the check can't tell which period is in the middle
        if (mod.modulation != LF_MODULATION_FSK || mod.bit_cycles >= 32) {
            assert(lf_host_wave_matches(&mod, &w, data + 12));
        }
        uint32_t blks[8];
        const uint8_t count = lf_protocol_t55xx_blocks(&lf_raw, data, blks);
        for (uint8_t i = 0; i < count; i++) {
            printf("%08X ", blks[i]);
        }
        printf("\n");
    }
    return 0;
}
"""

TWIN = r"""
#include <stdio.h>
#include "protocols/protocols.h"

int main(void) {
    for (uint32_t block0 = 0; block0 < (1u << 21); block0 += 8) {
        lf_modulation_t m;
        if (lf_modulation_from_t55xx(block0, &m)) {
            printf("%u %d %d %d %d %d %d %d\n", block0, m.modulation, m.coding, m.bit_cycles, m.sub_div_0,
                   m.sub_div_1, m.flags, m.frame_bits);
        }
    }
    return 0;
}
"""

# FSK2a at RF/50 with seven data blocks, the ICT format. The data is made up.
ICT_BLOCKS = [0x001070E0, *(0x01234567 * i & 0xFFFFFFFF for i in range(1, 8))]


def run_records(records):
    stdin = "\n".join(record.hex() for record in records) + "\n"
    return compile_and_run(RECORDS, sources=SOURCES, stdin=stdin).splitlines()


class TestLfRaw(unittest.TestCase):
    def test_import_matches_firmware(self):
        """The client and the firmware read every block 0 the same way."""
        firmware = {}
        for line in compile_and_run(TWIN, sources=SOURCES).splitlines():
            block0, *fields = map(int, line.split())
            firmware[block0] = tuple(fields)
        for block0 in range(0, 1 << 21, 8):
            mod = lf_raw.modulation_from_t55xx(block0)
            self.assertEqual(firmware.get(block0), mod, f"{block0:08X}")

    def test_blocks_play_and_convert_back(self):
        cards = [ICT_BLOCKS]
        for rate in range(8):
            for mode in (0x0, 0x8000, 0x10000, 0x18000, 0x1000, 0x2400, 0x3800):
                for count in range(1, 8):
                    # RF/100 and RF/50 aren't a whole number of fc/8 periods
                    if mode == 0x3800 and lf_raw.RATES[rate] % 8:
                        continue
                    if mode == 0x2400 and lf_raw.RATES[rate] % 4:
                        continue
                    cards.append(
                        [rate << 18 | mode | count << 5, *ICT_BLOCKS[1 : 1 + count]]
                    )
        # Manchester with the terminator, as Noralsy
        cards.append([0x00088068, *ICT_BLOCKS[1:4]])
        output = run_records([lf_raw.record_from_t55xx(card) for card in cards])
        for card, line in zip(cards, output):
            self.assertEqual(" ".join(f"{b:08X}" for b in card), line.strip())
        self.assertEqual(len(cards), len(output))

    def test_invalid_records(self):
        """The firmware refuses these records, and the client doesn't show them as cards."""
        good = lf_raw.record_from_t55xx(ICT_BLOCKS)
        bad = []
        for index, value in (
            (0, 0),  # version
            (0, 2),
            (1, 1),  # reserved bytes
            (3, 1),
            (4, 0),  # modulation
            (4, 4),
            (6, 0),  # bit_cycles
            (7, 0),  # sub_div_0
            (9, 0x04),  # a terminator on FSK
            (9, 0x30),  # the free FSK edge rule
            (10, 225),  # frame_bits
            (11, 0xFF),
            (5, 1),  # a coding for FSK
            (9, 0x40),  # flags with no meaning
            (9, 0x80),
        ):
            record = bytearray(good)
            record[index] = value
            bad.append(bytes(record))
        # Subcarrier divisors for ASK, a second one for PSK, an edge rule for PSK and ASK, and a bit past the frame's end
        ask = lf_raw.record_from_t55xx([0x00148040, 1, 2])
        psk = lf_raw.record_from_t55xx([0x00081040, 1, 2])
        for record, index, value in (
            (ask, 7, 8),
            (ask, 8, 8),
            (psk, 8, 2),
            (psk, 9, 0x10),
            (psk, 5, 0),
            (ask, 5, 3),
            (ask, 9, 0x10),
            (ask, 20, 0x80),
        ):
            record = bytearray(record)
            record[index] = value
            bad.append(bytes(record))
        self.assertNotIn("invalid", run_records([ask, psk]))
        for record in bad:
            label, shown = lf_raw.PROTOCOL.card_fields(record)[0]
            self.assertEqual("Not a valid Raw LF card", label, record.hex())
            self.assertEqual(record.hex().upper(), shown)
        for record in (good, ask, psk):
            self.assertEqual("Format", lf_raw.PROTOCOL.card_fields(record)[0][0])
        # 224 bits of FSK at RF/128 don't fit the buffer
        bad.append(lf_raw.record_from_t55xx([0x001C70E0, *ICT_BLOCKS[1:]]))
        self.assertEqual(["invalid"] * len(bad), run_records(bad))
        self.assertNotEqual(["invalid"], run_records([good]))

    def test_carrier_134(self):
        for blocks, name in (
            ([0x00148040, 1, 2], "ASK Manchester at 134.2 kHz, RF/64, 64 bits"),
            ([0x00081040, 1, 2], "PSK1 fc/2 at 134.2 kHz, RF/32, 64 bits"),
            (
                ICT_BLOCKS,
                "FSK fc/8 for a 0, fc/10 for a 1 at 134.2 kHz, RF/50, 224 bits",
            ),
        ):
            record = bytearray(lf_raw.record_from_t55xx(blocks))
            record[9] |= lf_raw.CARRIER_134
            fields = dict(lf_raw.PROTOCOL.describe_card(bytes(record)))
            self.assertEqual(name, fields["Format"])
            # A T5577 divides the reader's own carrier, so block 0 doesn't change
            (line,) = run_records([record])
            self.assertEqual(" ".join(f"{b:08X}" for b in blocks), line.strip())

    def test_client_refuses(self):
        for blocks in (
            [0x00148000, 0],  # no data blocks
            [0x00168040, 0, 0],  # extended mode
            [0x00148040, 0],  # one block short
            [0x00107068, 0, 0, 0],  # a terminator with FSK
        ):
            with self.assertRaises(ArgsParserError):
                lf_raw.record_from_t55xx(blocks)

    def test_dump_files(self):
        blocks = [*ICT_BLOCKS, 0, 0, 0, 0]
        with tempfile.TemporaryDirectory() as temp:
            binary = Path(temp) / "dump.bin"
            binary.write_bytes(struct.pack(">12I", *blocks))
            self.assertEqual(ICT_BLOCKS, lf_raw.blocks_from_dump(binary))
            text = Path(temp) / "dump.json"
            text.write_text(
                json.dumps(
                    {
                        "FileType": "t55x7",
                        "blocks": {str(i): f"{b:08X}" for i, b in enumerate(blocks)},
                    }
                )
            )
            self.assertEqual(ICT_BLOCKS, lf_raw.blocks_from_dump(text))
            for value in ("1FFFFFFFF", "-0000001", "0x000001", 5):
                damaged = {str(i): value if i == 3 else "00000000" for i in range(8)}
                text.write_text(json.dumps({"blocks": damaged}))
                with self.assertRaises(ArgsParserError):
                    lf_raw.blocks_from_dump(text)
            text.write_text("{}")
            binary.write_bytes(b"short")
            for path in (text, binary, Path(temp) / "missing.bin"):
                with self.assertRaises(ArgsParserError):
                    lf_raw.blocks_from_dump(path)

    def test_describe_card(self):
        fields = dict(
            lf_raw.PROTOCOL.describe_card(lf_raw.record_from_t55xx(ICT_BLOCKS))
        )
        self.assertEqual(
            "FSK fc/8 for a 0, fc/10 for a 1, RF/50, 224 bits", fields["Format"]
        )
        self.assertEqual("".join(f"{b:08X}" for b in ICT_BLOCKS[1:]), fields["Frame"])


if __name__ == "__main__":
    unittest.main()
