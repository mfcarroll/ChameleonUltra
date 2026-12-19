#!/usr/bin/env python3
"""Tests for the interactive LF exchange-log client (`lf interactive trace`).

The client reads a byte stream the firmware keeps in a flash area of its own
(``firmware/application/src/rfid/nfctag/lf/interactive/lf_ia_trace.c``). This checks the decoder
(``lf_ia_trace.py``) against a stream the firmware's own host test produced, and the transport
(``ChameleonCMD.lf_ia_log_info`` / ``lf_ia_log_read_all``) against a fake device replaying it.

The golden stream ``tests/lf_ia_trace_golden.bin`` is firmware-authored, so these tests fail if the
client and firmware ever disagree on the log's command ids, request format or entry layout — the exact
split that made ``lf interactive trace`` answer "API request fail, param error" before this fix.

Regenerate the golden after a format change:
    cd firmware/application/src/rfid/nfctag/lf/interactive/tests
    make test_lf_ia_trace
    ./test_lf_ia_trace --dump ../../../../../../../software/script/tests/lf_ia_trace_golden.bin
"""

import os
import struct
import sys
import unittest

CURRENT_DIR = os.path.split(os.path.abspath(__file__))[0]
sys.path.append(CURRENT_DIR.rsplit(os.sep, 1)[0])

import chameleon_com  # noqa: E402
import chameleon_cmd  # noqa: E402
import lf_ia_trace  # noqa: E402
from chameleon_enum import Command, Status  # noqa: E402

GOLDEN = os.path.join(CURRENT_DIR, "lf_ia_trace_golden.bin")


class FakeDevice:
    """A ``ChameleonCom`` stand-in that serves one log info blob and one stream, in small chunks.

    It checks each request's command and payload, so a client that sends the wrong command id or the
    old record-index request (the fault this fix fixes) fails here instead of on a real device.
    """

    def __init__(self, info: bytes, stream: bytes, chunk: int = 64):
        self.info = info
        self.stream = stream
        self.chunk = chunk
        self.reads = []

    def send_cmd_sync(self, cmd, data=b"", *args, **kwargs):
        if cmd == Command.LF_IA_LOG_INFO:
            assert data in (b"", None)
            return chameleon_com.Response(cmd, Status.SUCCESS, self.info)
        if cmd == Command.LF_IA_LOG_READ:
            assert len(data) == 4, "log read takes a 4-byte little-endian offset"
            (offset,) = struct.unpack("<I", data)
            self.reads.append(offset)
            end = len(self.stream)
            body = self.stream[offset:offset + self.chunk]
            return chameleon_com.Response(cmd, Status.SUCCESS, struct.pack("<II", offset, end) + body)
        raise AssertionError(f"unexpected command {cmd}")


def _make_info(stream: bytes) -> bytes:
    """A minimal valid lf_ia_trace_info_t whose byte counts match ``stream``."""
    fields = dict.fromkeys(lf_ia_trace.INFO_FIELDS, 0)
    fields["format"] = lf_ia_trace.LOG_FORMAT
    fields["state"] = 2  # ready
    fields["boot"] = 1
    fields["capacity"] = 192 * 1024
    fields["saved"] = len(stream)
    stats = dict.fromkeys(lf_ia_trace.STATS_FIELDS, 0)
    stats["sessions"] = 3
    stats["commands"] = 12
    stats["responses"] = 10
    return (
        lf_ia_trace.INFO.pack(*[fields[k] for k in lf_ia_trace.INFO_FIELDS])
        + lf_ia_trace.STATS.pack(*[stats[k] for k in lf_ia_trace.STATS_FIELDS])
    )


class TestCrc16(unittest.TestCase):
    def test_known_vector(self):
        # CRC-16/CCITT-FALSE check value for b"123456789".
        self.assertEqual(lf_ia_trace.crc16(b"123456789"), 0x29B1)


class TestDecodeGolden(unittest.TestCase):
    def setUp(self):
        with open(GOLDEN, "rb") as f:
            self.stream = f.read()
        self.entries, self.bad = lf_ia_trace.parse_stream(self.stream)

    def test_no_bad_runs(self):
        self.assertEqual(self.bad, [])

    def test_entry_shape(self):
        kinds = [e["type"] for e in self.entries]
        self.assertEqual(kinds.count("firmware"), 1)
        self.assertEqual(kinds.count("header"), 3)
        self.assertEqual(kinds.count("field_off"), 3)
        self.assertEqual(kinds.count("command"), 12)

    def test_sessions(self):
        headers = [e for e in self.entries if e["type"] == "header"]
        self.assertEqual([h["slot"] for h in headers], [1, 2, 3])
        offs = [e for e in self.entries if e["type"] == "field_off"]
        # session 1: no command; session 2: success (7 commands); session 3: failure (5 commands).
        self.assertEqual(
            [(o["commands"], o["outcome"]) for o in offs],
            [(0, lf_ia_trace.OUTCOME_NONE), (7, lf_ia_trace.OUTCOME_SUCCESS), (5, lf_ia_trace.OUTCOME_FAILURE)],
        )

    def test_first_command_fields(self):
        cmd = next(e for e in self.entries if e["type"] == "command")
        self.assertEqual(cmd["n_bits"], 5)
        self.assertEqual(cmd["decode"], 0)
        self.assertEqual(cmd["verdict"], 1)
        self.assertEqual(cmd["bits"], "10100")  # 0xA5, first five bits, MSB first
        self.assertEqual(cmd["ready"], 600)
        self.assertEqual(cmd["due"], 1568)
        self.assertEqual(cmd["n_tx_bits"], 37)
        self.assertTrue(cmd["flags"] & lf_ia_trace.CF_GAPS)
        self.assertIsNotNone(cmd["gaps"])


class TestTransport(unittest.TestCase):
    def setUp(self):
        with open(GOLDEN, "rb") as f:
            self.stream = f.read()
        self.dev = FakeDevice(_make_info(self.stream), self.stream)
        self.cmd = chameleon_cmd.ChameleonCMD(self.dev)

    def test_log_info_parses(self):
        info = lf_ia_trace.parse_info(self.cmd.lf_ia_log_info())
        self.assertEqual(info["format"], lf_ia_trace.LOG_FORMAT)
        self.assertEqual(info["stats"]["commands"], 12)

    def test_read_all_reassembles_the_stream(self):
        data = self.cmd.lf_ia_log_read_all()
        self.assertEqual(data, self.stream)
        # It must have paged through the stream, not read it in one request.
        self.assertGreater(len(self.dev.reads), 1)
        self.assertEqual(self.dev.reads[0], 0)

    def test_end_to_end_decode(self):
        entries, bad = lf_ia_trace.parse_stream(self.cmd.lf_ia_log_read_all())
        self.assertEqual(bad, [])
        self.assertEqual(sum(1 for e in entries if e["type"] == "command"), 12)


if __name__ == "__main__":
    unittest.main()
