#!/usr/bin/env python3
"""Tests for `lf emu options` and `lf emu status`, with no device."""

import contextlib
import io
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import chameleon_cli_unit
from chameleon_com import Response
from chameleon_enum import Command, Status
from chameleon_utils import UnexpectedResponseError


class FakeDevice:
    """Keeps one slot's options as the firmware does, and answers with a fixed status"""

    commands = ()

    def __init__(self, options=(0, 0, 0), status=b""):
        self.options = struct.pack("!BBh", *options)
        self.status = status  # as the firmware sends it, or a function of the request
        self.requests = []

    def send_cmd_sync(self, command, data=b"", status=0, timeout=3):
        data = bytes(data or b"")
        self.requests.append((command, data))
        if command == Command.GET_ACTIVE_SLOT:
            return Response(command, Status.SUCCESS, b"\x02")
        if command == Command.LF_EMU_STATUS:
            if callable(self.status):
                answer = self.status(data)
                if answer is None:
                    return Response(command, Status.PAR_ERR, b"")
                return Response(command, Status.SUCCESS, answer)
            return Response(command, Status.SUCCESS, self.status)
        if len(data) > 1:
            if data[1] > 4:
                return Response(command, Status.NOT_IMPLEMENTED, b"")
            self.options = data[1:]
        return Response(command, Status.SUCCESS, self.options)


class TestLfEmuCli(unittest.TestCase):
    def run_unit(self, unit, argv, device):
        args = unit.args_parser().parse_args(argv)
        unit.device_com = device
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            unit.on_exec(args)
        return output.getvalue()

    def options(self, argv, device):
        return self.run_unit(chameleon_cli_unit.LFEmuOptions(), argv, device)

    def test_show_changes_nothing(self):
        device = FakeDevice((2, 1, -108))
        text = self.options(["-s", "8"], device)
        self.assertEqual([(Command.LF_EMU_OPTIONS, b"\x07")], device.requests)
        self.assertIn("trim", text)
        self.assertIn("-108 ppm", text)
        # Without a slot, the active one
        self.options([], device)
        self.assertEqual((Command.LF_EMU_OPTIONS, b"\x02"), device.requests[-1])

    def test_mode_keeps_the_learned_reader(self):
        device = FakeDevice((0, 1, -108))
        self.options(["-s", "8", "-m", "trim"], device)
        self.assertEqual(
            (Command.LF_EMU_OPTIONS, struct.pack("!BBBh", 7, 2, 1, -108)),
            device.requests[-1],
        )

    def test_drive(self):
        device = FakeDevice((0, 0, 0))
        self.assertIn("drive", self.options(["-s", "8", "-m", "drive"], device))
        self.assertEqual(struct.pack("!BBh", 3, 0, 0), device.options)

    def test_start(self):
        device = FakeDevice((2, 1, -108))
        text = self.options(["-s", "8", "--start", "t5577"], device)
        self.assertEqual(struct.pack("!BBh", 2, 3, -108), device.options)
        self.assertIn("2.1 ms after the field", text)
        # Forgetting the reader keeps the start, and the start keeps the reader
        self.options(["-s", "8", "--forget"], device)
        self.assertEqual(struct.pack("!BBh", 2, 2, 0), device.options)
        device = FakeDevice((3, 3, -108))
        text = self.options(["-s", "8", "--start", "now"], device)
        self.assertEqual(struct.pack("!BBh", 3, 5, -108), device.options)
        self.assertIn("at once", text)
        self.assertNotIn("2.1 ms", text)

    def test_start_of_a_slot_in_the_default_mode(self):
        device = FakeDevice((0, 0, 0))
        self.assertIn("at once", self.options([], device))
        text = self.options(["--start", "now"], device)
        self.assertEqual(struct.pack("!BBh", 0, 4, 0), device.options)
        self.assertNotIn("2.1 ms", text)
        # Another mode keeps the start, and the default gives it back to the card type. No type starts late.
        self.options(["-m", "drive"], device)
        self.assertEqual(struct.pack("!BBh", 3, 4, 0), device.options)
        text = self.options(["--start", "default"], device)
        self.assertEqual(struct.pack("!BBh", 3, 0, 0), device.options)
        self.assertNotIn("2.1 ms", text)
        self.assertNotIn("2.1 ms", self.options(["-m", "stock"], device))

    def test_forget_keeps_the_mode(self):
        device = FakeDevice((2, 1, -108))
        text = self.options(["-s", "8", "--forget"], device)
        self.assertEqual(struct.pack("!BBh", 2, 0, 0), device.options)
        self.assertIn("none yet", text)

    def test_mode_that_is_not_built(self):
        unit = chameleon_cli_unit.LFEmuOptions()
        unit.device_com = FakeDevice()
        with self.assertRaises(UnexpectedResponseError):
            unit.cmd.lf_emu_options(8, 5)

    LOOKS = b"".join(
        struct.pack("!iHBB", *look)
        for look in ((-1086, 1700, 40, 0), (0, 40, 0, 1), (0, 40, 0, 9))
    )

    def status(self, answer, argv=()):
        device = FakeDevice(status=answer)
        text = self.run_unit(chameleon_cli_unit.LFEmuStatus(), argv, device)
        return text, [data for _, data in device.requests]

    def test_status(self):
        header = struct.pack("!BiHHHHH", 2, -1086, 3, 4, 1, 0, 0)
        text, requests = self.status(header + self.LOOKS + b"\0", ["--look"])
        self.assertEqual([b"\x03"], requests)
        self.assertIn("Trim in use: -108.6 ppm", text)
        self.assertIn("4 measurements (1 without an answer)", text)
        self.assertIn("weak field", text)
        self.assertIn("status 9", text)
        self.assertNotIn("drove", text)

    def test_status_of_a_driven_card(self):
        header = struct.pack("!BiHHHHH", 3, 20681, 1, 1, 0, 0, 0)
        for drives, expected in (1, "drove the antenna"), (0, "wasn't driven"):
            text, _ = self.status(header + self.LOOKS + bytes([drives]))
            self.assertIn("Mode: drive", text)
            self.assertIn("Trim in use: +2068.1 ppm", text)
            self.assertIn("ripple  1700", text)
            self.assertIn(expected, text)

    def test_status_of_a_card_that_takes_turns(self):
        header = struct.pack("!BiHHHHH", 4, -1086, 1, 1, 0, 0, 0)
        for turns, expected in (
            (0b000, "No field yet"),
            (0b010, "only a stock turn"),
            (0b101, "only a drive turn"),
            (0b110, "stock and drive turns, a stock turn last"),
            (0b111, "stock and drive turns, a drive turn last"),
        ):
            text, _ = self.status(header + self.LOOKS + bytes([turns]))
            self.assertIn("Mode: auto", text)
            self.assertIn(expected, text)
            self.assertEqual(bool(turns & 1), "Trim in use" in text)
            self.assertNotIn("wasn't driven", text)
        # Older firmware doesn't say
        text, _ = self.status(lambda r: header if r in (b"", b"\1") else None)
        self.assertIn("Mode: auto", text)

    def test_auto(self):
        device = FakeDevice((0, 1, -108))
        self.assertIn("auto", self.options(["-s", "8", "-m", "auto"], device))
        self.assertEqual(struct.pack("!BBh", 4, 1, -108), device.options)

    def test_status_of_other_firmware(self):
        """The command never fails because the firmware is older or newer. It shows what it can read."""
        header = struct.pack("!BiHHHHH", 2, -1086, 3, 4, 1, 0, 0)

        # Firmware from before the drive mode refuses the new request, and answers the old one without the last byte
        def old(request):
            return header + self.LOOKS if request in (b"", b"\1") else None

        for argv, last in ([], b""), (["--look"], b"\1"):
            text, requests = self.status(old, argv)
            self.assertEqual(last, requests[-1])
            self.assertIn("Trim in use: -108.6 ppm", text)
            self.assertIn("ripple  1700", text)
            self.assertNotIn("driven", text)
        # An extra byte that nobody asked for sits somewhere else, so the looks can't be read
        def extra(request):
            return old(request) and header + b"\0" + self.LOOKS

        text, _ = self.status(extra)
        self.assertIn("Trim in use: -108.6 ppm", text)
        self.assertNotIn("ripple", text)
        # Any other length, and a mode with another number
        whole = struct.pack("!BiHHHHH", 7, -1086, 3, 4, 1, 0, 0) + self.LOOKS + b"\1"
        for length in range(len(whole) + 1):
            text, _ = self.status(whole[:length])
            self.assertIn("Mode: 7" if length >= 15 else "too short", text)
        text, _ = self.status(whole + b"more")
        self.assertIn("3 fields", text)


if __name__ == "__main__":
    unittest.main()
