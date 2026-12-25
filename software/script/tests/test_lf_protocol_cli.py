#!/usr/bin/env python3
"""Tests for the CLI commands that lf_protocols modules get, with a made-up card type and no device."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import chameleon_cli_unit
import lf_protocols
from chameleon_com import Response
from chameleon_enum import Command, Status, TagSpecificType
from chameleon_utils import ArgsParserError, UnexpectedResponseError

# The made-up type borrows a number, because the enum has none to spare
ACME_MODULE = """
from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol


class Acme(LFProtocol):
    tag_type = TagSpecificType.EM410X_16
    name = "acme"
    title = "ACME"

    def add_card_args(self, parser):
        parser.add_argument("--cn", type=int)

    def card_from_args(self, args):
        if args.cn is None:
            return None
        if not 0 <= args.cn <= 0xFFFFFFFF:
            raise ArgsParserError("CN must be 0-4294967295")
        return args.cn.to_bytes(4, "big")

    def describe_card(self, card_data):
        return [("Card", str(int.from_bytes(card_data, "big")))]


PROTOCOL = Acme()
"""


class FakeDevice:
    """Records requests and answers from a table"""

    commands = ()

    def __init__(self, answers):
        self.answers = answers
        self.requests = []

    def send_cmd_sync(self, command, data=b"", status=0, timeout=3):
        self.requests.append((command, bytes(data or b"")))
        return Response(command, *self.answers[command])


class TestLfProtocolCli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "acme_for_test.py").write_text(ACME_MODULE)
            with mock.patch.object(lf_protocols, "__path__", [temp]):
                cls.protocols = lf_protocols.load_protocols()
        cls.lf = chameleon_cli_unit.CLITree(root=True)
        with mock.patch.object(chameleon_cli_unit, "lf", cls.lf):
            for protocol in cls.protocols.values():
                chameleon_cli_unit.add_lf_protocol_commands(protocol)

    def run_command(self, name, argv, answers):
        """Run a command's on_exec() and return (requests, output)"""
        node = next(c for c in self.lf.children[0].children if c.name == name)
        device = FakeDevice(answers)
        assert node.cls is not None
        unit = node.cls()
        args = unit.args_parser().parse_args(argv)
        output = io.StringIO()
        unit.device_com = device
        with contextlib.redirect_stdout(output):
            unit.on_exec(args)
        return device.requests, output.getvalue()

    def test_module_is_found(self):
        self.assertEqual([TagSpecificType.EM410X_16], list(self.protocols))
        group = self.lf.children[0]
        self.assertEqual("acme", group.name)
        self.assertEqual(
            ["read", "write", "econfig"], [child.name for child in group.children]
        )

    def test_read(self):
        card = bytes([0, 0, 0x05, 0x39])
        requests, output = self.run_command(
            "read", [], {Command.LF_PROTOCOL_SCAN: (Status.LF_TAG_OK, card)}
        )
        self.assertEqual([(Command.LF_PROTOCOL_SCAN, b"\x00\x65")], requests)
        self.assertIn("1337", output)

    def test_read_not_implemented(self):
        with self.assertRaises(UnexpectedResponseError):
            self.run_command(
                "read", [], {Command.LF_PROTOCOL_SCAN: (Status.NOT_IMPLEMENTED, b"")}
            )

    def test_write(self):
        answers = {
            Command.LF_T55XX_WRITE_FEATURES: (Status.SUCCESS, b"\x01"),
            Command.LF_PROTOCOL_WRITE_TO_T55XX: (Status.LF_TAG_OK, b""),
        }
        requests, _ = self.run_command("write", ["--cn", "1337"], answers)
        command, data = requests[-1]
        self.assertEqual(Command.LF_PROTOCOL_WRITE_TO_T55XX, command)
        self.assertEqual(b"\x00\x65\x00\x00\x05\x39", data[:6])
        # The new key and the old keys, then the flag for no password
        self.assertEqual(1, (len(data) - 6) % 4)
        self.assertEqual(0x01, data[-1])

        requests, _ = self.run_command(
            "write", ["--cn", "1337", "--password", "11223344"], answers
        )
        self.assertEqual(bytes.fromhex("11223344"), requests[-1][1][6:10])
        self.assertEqual(0x02, requests[-1][1][-1])

        with self.assertRaises(ArgsParserError):
            self.run_command("write", [], answers)

    def test_econfig(self):
        requests, output = self.run_command(
            "econfig",
            ["--cn", "1337"],
            {Command.LF_PROTOCOL_SET_EMU_DATA: (Status.SUCCESS, b"")},
        )
        self.assertEqual(
            [(Command.LF_PROTOCOL_SET_EMU_DATA, b"\x00\x65\x00\x00\x05\x39")], requests
        )
        self.assertIn("1337", output)

        requests, output = self.run_command(
            "econfig",
            [],
            {Command.LF_PROTOCOL_GET_EMU_DATA: (Status.SUCCESS, b"\x00\x00\x00\x07")},
        )
        self.assertEqual([(Command.LF_PROTOCOL_GET_EMU_DATA, b"\x00\x65")], requests)
        self.assertIn("7", output)


if __name__ == "__main__":
    unittest.main()
