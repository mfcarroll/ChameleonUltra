#!/usr/bin/env python3
"""Host tests for `lf raw identify`: raw records from T55x7 blocks against every thin codec's decode()."""

import contextlib
import io
import random
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import chameleon_cli_unit
from chameleon_com import Response
from chameleon_enum import Command, SlotNumber, Status, TagSpecificType
from chameleon_utils import ArgsParserError, UnexpectedResponseError
from lf_host import REGISTRY_SOURCES, compile_and_run
from lf_protocols import lf_raw

# "cards <seed>" prints "<type name> <data size> <card data> <T5577 blocks>" for cards of every type with a decoder: the
# factory card, and random cards that the type encodes. Otherwise it reads raw records and prints their matches.
IDENTIFY = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "protocols/protocols.h"

extern const protocol lf_raw;

static void print_hex(const uint8_t *data, size_t size) {
    for (size_t i = 0; i < size; i++) {
        printf("%02x", data[i]);
    }
}

static void card(const protocol *p, const uint8_t *data) {
    uint32_t blks[8];
    // A T5577 can't hold every card
    const uint8_t count = lf_protocol_t55xx_blocks(p, data, blks);
    if (count == 0) {
        return;
    }
    printf("%d ", p->tag_type);
    print_hex(data, p->data_size);
    for (uint8_t i = 0; i < count; i++) {
        printf(" %08x", blks[i]);
    }
    printf("\n");
}

int main(int argc, char **argv) {
    const protocol *p;
    if (argc > 1) {
        srand((unsigned)atoi(argv[1]));
        for (uint8_t i = 0; (p = lf_protocol_at(i)) != NULL; i++) {
            assert(lf_protocol_find(p->tag_type) == p);
            if (p->decode == NULL) {
                continue;
            }
            card(p, p->factory_data);
            int made = 0;
            for (int attempt = 0; attempt < 20000 && made < 20; attempt++) {
                uint8_t data[LF_PROTOCOL_DATA_MAX] = {0};
                uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
                uint8_t back[LF_PROTOCOL_DATA_MAX] = {0};
                for (size_t k = 0; k < p->data_size; k++) {
                    data[k] = (uint8_t)(rand() >> 8);
                }
                // Some types encode data that their decoder doesn't return the same way
                if (p->encode(data, frame) && p->decode(frame, back) && memcmp(data, back, p->data_size) == 0) {
                    card(p, data);
                    made++;
                }
            }
        }
        assert(lf_protocol_at(255) == NULL);
        return 0;
    }
    char hex[128];
    while (scanf("%127s", hex) == 1) {
        uint8_t record[LF_PROTOCOL_DATA_MAX] = {0};
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        lf_modulation_t mod;
        for (size_t i = 0; i < lf_raw.data_size; i++) {
            unsigned int byte;
            assert(sscanf(hex + 2 * i, "%2x", &byte) == 1);
            record[i] = (uint8_t)byte;
        }
        assert(lf_raw.describe(record, &mod) && lf_raw.encode(record, frame));
        for (uint8_t i = 0; (p = lf_protocol_at(i)) != NULL; i++) {
            uint8_t data[LF_PROTOCOL_DATA_MAX + 1];
            memset(data, 0x5A, sizeof(data));
            uint8_t differences;
            const bool found = lf_protocol_identify(p, &mod, frame, data, &differences);
            assert(data[found ? p->data_size : 0] == 0x5A);  // it writes data_size bytes, or none
            if (found) {
                printf("%d ", p->tag_type);
                print_hex(data, p->data_size);
                printf(" %d ", differences);
            }
        }
        printf("\n");
    }
    return 0;
}
"""

CFLAGS = (
    "-Wno-unused-parameter",
    "-Wno-sign-compare",
    "-fsanitize=address,undefined",
)


def run(args=(), stdin=None):
    return compile_and_run(
        IDENTIFY, sources=REGISTRY_SOURCES, args=args, cflags=CFLAGS, stdin=stdin
    ).splitlines()


def identify_signals(records):
    """A list of {type number: (card data as hex, differences)} for the records"""
    lines = run(stdin="\n".join(record.hex() for record in records) + "\n")
    assert len(lines) == len(records)
    found = []
    for line in lines:
        fields = line.split()
        matches = zip(map(int, fields[::3]), fields[1::3], map(int, fields[2::3]))
        found.append({number: (data, flags) for number, data, flags in matches})
    return found


def identify(records):
    """A list of {type number: card data as hex} for the records"""
    return [
        {number: data for number, (data, _) in matches.items()}
        for matches in identify_signals(records)
    ]


class FakeDevice:
    """Answers from a table and records the requests"""

    commands = ()

    def __init__(self, answers):
        self.answers = answers
        self.requests = []

    def send_cmd_sync(self, command, data=b"", status=0, timeout=3):
        self.requests.append((command, bytes(data or b"")))
        # An answer for this exact request goes before one for the command
        answer = self.answers.get(command, (Status.SUCCESS, b""))
        return Response(command, *self.answers.get(self.requests[-1], answer))


class TestIdentify(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cards = []
        for line in run(args=["1"]):
            number, data, *blocks = line.split()
            cls.cards.append((int(number), data, [int(b, 16) for b in blocks]))

    def test_every_type_is_found_from_its_t55x7_blocks(self):
        types = {number for number, _, _ in self.cards}
        self.assertGreaterEqual(len(types), 18)
        found = identify([lf_raw.record_from_t55xx(b) for _, _, b in self.cards])
        for (number, data, _), matches in zip(self.cards, found):
            self.assertEqual(data, matches.get(number), TagSpecificType(number))

    def test_carrier_134(self):
        """A record with the 134.2 kHz flag is only a card of a type that has it too."""
        records = [bytearray(lf_raw.record_from_t55xx(b)) for _, _, b in self.cards]
        for record in records:
            record[9] |= lf_raw.CARRIER_134
        for (number, data, _), matches in zip(self.cards, identify(records)):
            fdxb = number == TagSpecificType.FDXB
            self.assertEqual({number: data} if fdxb else {}, matches)

    def test_only_a_terminator_differs(self):
        """A type plays its own T55x7 clone's signal, except for the terminator, FDX-B's carrier and PAC's levels."""
        always = {
            TagSpecificType.FDXB: lf_raw.CARRIER_134,
            TagSpecificType.PAC: lf_raw.INVERT,
        }
        records, expected = [], []
        for number, data, blocks in self.cards:
            records.append(lf_raw.record_from_t55xx(blocks))
            differences = always.get(number, 0)
            expected.append((number, (data, differences)))
            if blocks[0] & 0x08 and not blocks[0] & 0x20000:
                blocks = [blocks[0] ^ 0x08, *blocks[1:]]
                records.append(lf_raw.record_from_t55xx(blocks))
                expected.append((number, (data, differences | lf_raw.TERMINATOR)))
        self.assertIn(lf_raw.TERMINATOR, [match[1] for _, match in expected])
        for (number, match), matches in zip(expected, identify_signals(records)):
            self.assertEqual(match, matches.get(number), TagSpecificType(number))

    def test_frame_can_start_anywhere(self):
        rng = random.Random(2)
        records, cards = [], []
        for number, data, (block0, *words) in self.cards:
            if block0 & 0x08 and not block0 & 0x20000:
                continue  # with a terminator the frame has one start
            bits = "".join(f"{word:032b}" for word in words)
            shift = rng.randrange(1, len(bits))
            bits = bits[shift:] + bits[:shift]
            words = [int(bits[i : i + 32], 2) for i in range(0, len(bits), 32)]
            records.append(lf_raw.record_from_t55xx([block0, *words]))
            cards.append((number, data))
        for (number, data), matches in zip(cards, identify(records)):
            self.assertIn(number, matches)

    def test_other_formats_and_damage_match_nothing(self):
        gallagher = [c for c in self.cards if c[0] == TagSpecificType.Gallagher][0]
        block0, *words = gallagher[2]
        records = [
            lf_raw.record_from_t55xx([block0 ^ 0x000C0000, *words]),  # RF/40
            lf_raw.record_from_t55xx([block0 ^ 0x00018000, *words]),  # biphase
            lf_raw.record_from_t55xx([block0, *(w ^ 0xFFFFFFFF for w in words)]),
            lf_raw.record_from_t55xx([block0, words[0], words[1] ^ 0x100, words[2]]),
            # The card's blocks and one more
            lf_raw.record_from_t55xx([(block0 & ~0xE0) | 0x80, *words, 0]),
        ]
        self.assertEqual([{}] * len(records), identify(records))

    def test_em410x_sent_twice_is_not_electra(self):
        words = [0xFFEFB4DD, 0xFBDF4620]
        record = lf_raw.record_from_t55xx([0x00148080, *words, *words])
        self.assertEqual([{100: "deadbeef88"}], identify([record]))

    def test_em410x_with_a_damaged_repeat_is_not_electra(self):
        first, second = words = [0xFFEFB4DD, 0xFBDF4620]
        records = [
            lf_raw.record_from_t55xx([0x00148080, *words, first ^ 1 << bit, second])
            for bit in range(32)
        ] + [
            lf_raw.record_from_t55xx([0x00148080, *words, first, second ^ 1 << bit])
            for bit in range(32)
        ]
        records.append(
            lf_raw.record_from_t55xx([0x00148080, *words, first, second ^ 0xFF])
        )
        self.assertEqual([{}] * len(records), identify(records))
        # Nine different bits are over the limit
        electra = lf_raw.record_from_t55xx(
            [0x00148080, *words, first ^ 0x100, second ^ 0xFF]
        )
        self.assertEqual([{104: "deadbeef88ffefb5ddfbdf46df"}], identify([electra]))

    def test_random_data_matches_nothing(self):
        rng = random.Random(3)
        records = []
        for block0 in sorted({blocks[0] for _, _, blocks in self.cards}):
            for _ in range(200):
                words = [rng.getrandbits(32) for _ in range(block0 >> 5 & 7)]
                records.append(lf_raw.record_from_t55xx([block0, *words]))
        found = [(r.hex(), m) for r, m in zip(records, identify(records)) if m]
        self.assertEqual([], found)

    def run_cli(self, argv, answers):
        self.device = device = FakeDevice(answers)
        unit = chameleon_cli_unit.LFRawIdentify()
        unit.device_com = device
        unit.slot_num = SlotNumber.SLOT_8
        args = unit.args_parser().parse_args(argv)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            unit.on_exec(args)
        return device.requests, output.getvalue()

    def test_command(self):
        record = lf_raw.record_from_t55xx([0x00148040, 0xFFEFB4DD, 0xFBDF4620])
        card = bytes.fromhex("DEADBEEF88")
        answer = struct.pack("!HBB", TagSpecificType.EM410X, 0, 5) + card
        slot = {
            Command.LF_PROTOCOL_GET_EMU_DATA: (Status.SUCCESS, record),
            Command.LF_RAW_IDENTIFY: (Status.SUCCESS, answer),
        }
        get = (Command.LF_PROTOCOL_GET_EMU_DATA, b"\x00\xbe")
        ask = (Command.LF_RAW_IDENTIFY, record)
        requests, output = self.run_cli([], slot)
        self.assertEqual([get, ask], requests)
        self.assertIn("EM410X", output)
        self.assertIn("DEADBEEF88", output)
        self.assertNotIn("Not the same signal", output)
        blocks = ["--blocks", "00148040,FFEFB4DD,FBDF4620"]
        requests, _ = self.run_cli(blocks, slot)
        self.assertEqual([ask], requests)
        with self.assertRaises(ArgsParserError):
            self.run_cli([*blocks, "--convert"], slot)

        to_em410x = [
            (Command.SET_SLOT_TAG_TYPE, b"\x07\x00\x64"),
            (Command.LF_PROTOCOL_SET_EMU_DATA, b"\x00\x64" + card),
        ]
        requests, _ = self.run_cli(["--convert"], slot)
        self.assertEqual([get, ask, *to_em410x], requests)

        # No match, or two: the slot stays as it is
        for data in (b"", answer * 2):
            with self.assertRaises(ArgsParserError):
                self.run_cli(
                    ["--convert"], {**slot, Command.LF_RAW_IDENTIFY: (0x68, data)}
                )
            self.assertEqual([get, ask], self.device.requests)

        # A type that this client doesn't know
        other = struct.pack("!HBB", 998, 0, 1) + b"\xab"
        _, output = self.run_cli(
            [], {**slot, Command.LF_RAW_IDENTIFY: (Status.SUCCESS, other)}
        )
        self.assertIn("998", output)

    def test_command_reports_another_signal(self):
        record = lf_raw.record_from_t55xx([0x00148040, 0xFFEFB4DD, 0xFBDF4620])
        texts = ("sequence terminator", "two signal levels", "difference 0x80")
        for differences, expected in (
            (0, ()),
            (lf_raw.TERMINATOR, texts[:1]),
            (lf_raw.INVERT, texts[1:2]),
            (lf_raw.TERMINATOR | lf_raw.INVERT | 0x80, texts),
        ):
            answer = struct.pack("!HBB", TagSpecificType.EM410X, differences, 5)
            answers = {
                Command.LF_PROTOCOL_GET_EMU_DATA: (Status.SUCCESS, record),
                Command.LF_RAW_IDENTIFY: (Status.SUCCESS, answer + b"\x01" * 5),
            }
            for argv in ([], ["--convert"]):
                with self.subTest(differences=differences, argv=argv):
                    _, output = self.run_cli(argv, answers)
                    self.assertEqual(len(expected), output.count("Not the same signal"))
                    for text in expected:
                        self.assertIn(text, output)

    def test_failed_convert_restores_the_raw_card(self):
        """Only the new card is refused, so the restore works, and the command must still fail."""
        record = lf_raw.record_from_t55xx([0x00148040, 0xFFEFB4DD, 0xFBDF4620])
        card = b"\x01" * 5
        answer = struct.pack("!HBB", TagSpecificType.EM410X, 0, 5) + card
        refused = (Command.LF_PROTOCOL_SET_EMU_DATA, b"\x00\x64" + card)
        with self.assertRaises(UnexpectedResponseError):
            self.run_cli(
                ["--convert"],
                {
                    Command.LF_PROTOCOL_GET_EMU_DATA: (Status.SUCCESS, record),
                    Command.LF_RAW_IDENTIFY: (Status.SUCCESS, answer),
                    refused: (Status.PAR_ERR, b""),
                },
            )
        self.assertEqual(
            (Command.LF_PROTOCOL_SET_EMU_DATA, b"\x00\xbe" + record),
            self.device.requests[-1],
        )
        self.assertEqual(
            (Command.SET_SLOT_TAG_TYPE, b"\x07\x00\xbe"), self.device.requests[-2]
        )


if __name__ == "__main__":
    unittest.main()
