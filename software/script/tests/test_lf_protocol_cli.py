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
        if card_data[0] == 0xEE:
            raise ValueError("not an ACME card")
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

    def test_existing_group_keeps_its_commands(self):
        root = chameleon_cli_unit.CLITree(root=True)
        group = root.subgroup("acme", "Another ACME group")
        own = [
            group.command(name)(chameleon_cli_unit.HWSlotList)
            for name in ("read", "write")
        ]
        with mock.patch.object(chameleon_cli_unit, "lf", root):
            chameleon_cli_unit.add_lf_protocol_commands(
                self.protocols[TagSpecificType.EM410X_16]
            )
        self.assertEqual([group], root.children)
        self.assertEqual(["read", "write", "econfig"], [c.name for c in group.children])
        self.assertEqual(own, [c.cls for c in group.children[:2]])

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

    def test_econfig_shows_data_that_is_not_a_card(self):
        _, output = self.run_command(
            "econfig",
            [],
            {
                Command.LF_PROTOCOL_GET_EMU_DATA: (
                    Status.SUCCESS,
                    bytes.fromhex("EE010203"),
                )
            },
        )
        self.assertIn("Not a valid ACME card", output)
        self.assertIn("EE010203", output)

    def test_refused_card_says_why(self):
        for name, command, reason in (
            ("econfig", Command.LF_PROTOCOL_SET_EMU_DATA, "slot's type"),
            ("write", Command.LF_PROTOCOL_WRITE_TO_T55XX, "block 7"),
        ):
            answers = {
                Command.LF_T55XX_WRITE_FEATURES: (Status.SUCCESS, b"\x01"),
                command: (Status.PAR_ERR, b""),
            }
            with self.assertRaisesRegex(UnexpectedResponseError, reason):
                self.run_command(name, ["--cn", "1337"], answers)

    def test_slot_list_shows_data_that_is_not_a_card(self):
        slot_info = [{"hf": 0, "lf": 0} for _ in range(8)]
        slot_info[2]["lf"] = TagSpecificType.EM410X_16
        cmd = mock.Mock()
        cmd.get_slot_info.return_value = slot_info
        cmd.get_active_slot.return_value = 0
        cmd.get_enabled_slots.return_value = [{"hf": False, "lf": True}] * 8
        cmd.get_all_slot_nicks.return_value = [{"hf": "", "lf": ""}] * 8
        cmd.lf_protocol_get_emu_data.return_value = bytes.fromhex("EE010203")
        unit = chameleon_cli_unit.HWSlotList()
        unit._device_cmd = cmd
        output = io.StringIO()
        args = unit.args_parser().parse_args([])
        with mock.patch.object(chameleon_cli_unit, "LF_PROTOCOLS", self.protocols):
            with contextlib.redirect_stdout(output):
                unit.on_exec(args)
        self.assertIn("EE010203", output.getvalue())
        # The slot that was active before is active again
        self.assertEqual(1, cmd.set_active_slot.call_args_list[-1].args[0])

    def test_em410x_econfig_names_the_other_command(self):
        slot_info = [{"hf": 0, "lf": TagSpecificType.EM410X} for _ in range(8)]
        slot_info[2]["lf"] = TagSpecificType.EM410X_16
        cmd = mock.Mock()
        cmd.get_slot_info.return_value = slot_info
        unit = chameleon_cli_unit.LFEM410xEconfig()
        unit._device_cmd = cmd
        args = unit.args_parser().parse_args(["--id", "0102030405"])
        with mock.patch.object(chameleon_cli_unit, "LF_PROTOCOLS", self.protocols):
            unit.slot_num = chameleon_cli_unit.SlotNumber.SLOT_3
            with self.assertRaisesRegex(
                ArgsParserError, "The type of slot 3 is ACME. Use `lf acme econfig`"
            ):
                unit.on_exec(args)
            cmd.em410x_set_emu_id.assert_not_called()
            unit.slot_num = chameleon_cli_unit.SlotNumber.SLOT_1
            with contextlib.redirect_stdout(io.StringIO()):
                unit.on_exec(args)
        cmd.em410x_set_emu_id.assert_called_once_with(bytes.fromhex("0102030405"))

    def test_parse_hex(self):
        self.assertEqual(b"\x01\xab", lf_protocols.parse_hex("01aB", "--raw", 2))
        for value in ("01a", "01abcd", "01 ab", "01ag", ""):
            with self.assertRaisesRegex(ArgsParserError, "--raw must be exactly 4"):
                lf_protocols.parse_hex(value, "--raw", 2)


if __name__ == "__main__":
    unittest.main()
