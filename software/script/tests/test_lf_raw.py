#!/usr/bin/env python3
"""Host tests for the general raw LF type: the firmware codec and the client's T55x7 import."""

import json
import random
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

# Reads records as hex. Prints "invalid", or the T5577 blocks, after it checks the waveform against the frame. Any
# argument skips that check.
RECORDS = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"

extern const protocol lf_raw;

int main(int argc, char **argv) {
    (void)argv;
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
        if (argc == 1 && (mod.modulation != LF_MODULATION_FSK || mod.bit_cycles >= 32)) {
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
    uint32_t block0;
    while (scanf("%u", &block0) == 1) {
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


def run_records(records, check_wave=True):
    stdin = "\n".join(record.hex() for record in records) + "\n"
    return compile_and_run(
        RECORDS,
        sources=SOURCES,
        args=() if check_wave else ("valid",),
        stdin=stdin,
    ).splitlines()


class TestLfRaw(unittest.TestCase):
    def test_import_matches_firmware(self):
        """The client and the firmware read every block 0 the same way."""
        words = set(range(0, 1 << 21, 8))
        rng = random.Random(1)
        for _ in range(100000):
            # Extended mode with a valid modulation in most words, and any master key in some
            key = rng.choice((6, 9, 6, 9, rng.randrange(16)))
            mode = rng.choice((0, 1, 2, 3, 4, 5, 6, 7, 8, 16, 24, rng.randrange(32)))
            words.add(key << 28 | rng.getrandbits(24) & ~0x1F000 | 0x20000 | mode << 12)
        firmware = {}
        stdin = "\n".join(map(str, words))
        for line in compile_and_run(TWIN, sources=SOURCES, stdin=stdin).splitlines():
            block0, *fields = map(int, line.split())
            firmware[block0] = tuple(fields)
        for block0 in words:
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
        # The terminator: Manchester as Noralsy, direct, FSK2a
        for block0 in (0x00088068, 0x00080068, 0x00107068):
            cards.append([block0, *ICT_BLOCKS[1:4]])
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
            (9, 0x06),  # a terminator on an FSK frame that plays twice
            (9, 0x30),  # LF_FSK_WHOLE_FRAME, which a raw record can't have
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
        long = bytearray(good)
        long[6] = 128
        bad.append(bytes(long))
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

    def test_undamped_period_of_a_slow_fsk_terminator(self):
        # RF/255 and three tone periods of 75 cycles leave 285 undamped cycles. At 134.2 kHz that is 33,915 ticks, and an
        # entry holds 32,766.
        mod = lf_raw.Modulation(lf_raw.FSK, 0, 255, 75, 75, lf_raw.TERMINATOR, 32)
        faster = mod._replace(flags=lf_raw.TERMINATOR | lf_raw.CARRIER_134)
        frame = bytes(lf_raw.FRAME_MAX_BYTES)
        records = [bytes([1, 0, 0, 0]) + m.pack() + frame for m in (mod, faster)]
        valid, invalid = run_records(records)
        self.assertNotEqual("invalid", valid)
        self.assertEqual("invalid", invalid)
        self.assertIsNone(lf_raw.refusal(mod, frame))
        self.assertIsNotNone(lf_raw.refusal(faster, frame))

    def test_client_refuses(self):
        for blocks in (
            [0x00148040, 0],  # one block short
            [0x00081C40, 0, 0],  # the reserved PSK subcarrier
            [0x0008F040, 0, 0],  # a modulation with no meaning
        ):
            with self.assertRaises(ArgsParserError):
                lf_raw.record_from_t55xx(blocks)
        for blocks, reason in (
            ([0x00081068, 0, 0, 0], "terminator"),  # PSK1
            ([0x00090068, 0, 0, 0], "terminator"),  # biphase
            ([0x00101840, 0, 0], "RF/50 isn't one of fc/8"),
            ([0x00007040, 0xFFFFFFFF, 0], "too fast for fc/8 and fc/10"),
            ([0x60028040, 0, 0], "RF/2 is too fast"),
            ([0x603E8088, 0, 0, 0, 0], "up to 3 data blocks"),
            ([0x001C70E0, *ICT_BLOCKS[1:]], "3287 .* holds 1408"),
        ):
            with self.assertRaisesRegex(ArgsParserError, reason):
                lf_raw.record_from_t55xx(blocks)

    def test_client_and_firmware_refuse_the_same(self):
        """The client's check gives the firmware's answer at the edge of the waveform buffer and of the bit rate."""
        rng = random.Random(1)
        records, playable = [], []
        for _ in range(3000):
            # Extended mode's rates with a few modulations and lengths, with and without the terminator
            mode = rng.choice(
                (0x0, 0x8000, 0x10000, 0x4000, 0x5000, 0x5000, 0x1000, 0x2400, 0x3800)
            )
            block0 = (
                0x60020000 | rng.randrange(64) << 18 | mode | rng.randint(1, 7) << 5
            )
            words = [rng.getrandbits(32) for _ in range(7)]
            mod, frame = lf_raw.t55xx_frame([block0, *words])
            assert mod is not None
            if rng.random() < 0.5:
                mod = mod._replace(flags=mod.flags | lf_raw.TERMINATOR)
            if rng.random() < 0.3:
                mod = mod._replace(flags=mod.flags | lf_raw.CARRIER_134)
            records.append(bytes([1, 0, 0, 0]) + mod.pack() + frame.ljust(28, b"\x00"))
            playable.append(lf_raw.refusal(mod, frame) is None)
        output = run_records(records)
        self.assertEqual(playable, [line != "invalid" for line in output])
        self.assertGreater(playable.count(True), 500)
        self.assertGreater(playable.count(False), 500)

    def test_extended_mode_and_maxblock_0(self):
        a, b = 0x12345678, 0x9ABCDEF1
        inverted = [a ^ 0xFFFFFFFF, b ^ 0xFFFFFFFF]
        data = lf_raw.record_from_t55xx([0x00148000])
        self.assertEqual(data[12:16], bytes.fromhex("00148000"))
        # RF/64 as extended mode writes it. Inverse data sends the inverted blocks.
        for block0, basic, words in (
            (0x607E8040, 0x00148040, [a, b]),
            (0x607E8042, 0x00148040, inverted),
            (0x607E0042, 0x00140040, inverted),
            (0x607E2042, 0x00142040, inverted),
            (0x607E3042, 0x00143040, inverted),
            (0x607F0042, 0x00158040, [a, b]),
            (0x607E5042, 0x00147040, [a, b]),
            (0x607E1042, 0x00141040, [a, b]),
            # Not extended mode: the master key is 0
            (0x00168040, 0x00148040, [a, b]),
        ):
            self.assertEqual(
                lf_raw.record_from_t55xx([basic, *words]),
                lf_raw.record_from_t55xx([block0, a, b]),
                f"{block0:08X}",
            )
        # The start marker's two bits alternate
        for block0, frame in (
            (0x607E8028, f"10{a:032b}01{a:032b}"),
            (0x607E802A, f"10{inverted[0]:032b}01{inverted[0]:032b}"),
        ):
            record = lf_raw.record_from_t55xx([block0, a])
            bits = "".join(f"{byte:08b}" for byte in record[12:])
            self.assertEqual(68, record[10])
            self.assertEqual(frame, bits[:68])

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

    def test_client_shows_only_records_that_the_firmware_plays(self):
        rng = random.Random(1)
        good = [
            lf_raw.record_from_t55xx([block0, *ICT_BLOCKS[1:]])
            for block0 in (0x001070E0, 0x00148040, 0x00080068, 0x00090060, 0x00081040)
        ]
        records = [bytes(40), b"\xff" * 40, *good]
        records += [rng.randbytes(40) for _ in range(200)]
        for record in good:
            for bit in range(320):
                damaged = bytearray(record)
                damaged[bit // 8] ^= 0x80 >> bit % 8
                records.append(bytes(damaged))
        # Formats near the limits
        for _ in range(6000):
            modulation = rng.choice((lf_raw.ASK, lf_raw.FSK, lf_raw.PSK))
            fsk = modulation == lf_raw.FSK
            mod = lf_raw.Modulation(
                modulation,
                0 if fsk else rng.randrange(4),
                rng.choice((rng.randrange(256), rng.randrange(12), 8, 32, 50, 64)),
                0 if modulation == lf_raw.ASK else rng.choice((0, 2, 4, 5, 8, 10)),
                rng.choice((0, 1, 2, 3, 5, 8, 10, 255)) if fsk else 0,
                rng.choice((0, 0, rng.randrange(8), rng.randrange(64) if fsk else 1)),
                rng.choice((0, 1, 32, 64, 96, 224, 225, rng.randrange(1, 225))),
            )
            bits = min(mod.frame_bits, 224)
            frame = rng.getrandbits(224) >> (224 - bits) << (224 - bits)
            records.append(
                lf_raw.RECORD_HEADER + mod.pack() + frame.to_bytes(28, "big")
            )
        shown = [
            lf_raw.PROTOCOL.card_fields(record)[0][0] == "Format" for record in records
        ]
        plays = [line != "invalid" for line in run_records(records, check_wave=False)]
        for record, client, firmware in zip(records, shown, plays):
            self.assertEqual(firmware, client, record.hex())
        self.assertGreater(plays.count(True), 1000)
        self.assertGreater(plays.count(False), 1000)
        label, data = lf_raw.PROTOCOL.card_fields(bytes(40))[0]
        self.assertEqual(("Not a valid Raw LF card", "00" * 40), (label, data))


if __name__ == "__main__":
    unittest.main()
