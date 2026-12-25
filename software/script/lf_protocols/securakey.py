"""
Securakey cards, 96-bit and 64-bit ("Securakey Short").

The slot holds the frame's nine data bytes, without the preamble and the zero after each byte. Byte 0 is 0 for a short
card. In the longer form byte 0 is 0x40 plus the length of the Wiegand number.
"""

import argparse
import re
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol

DATA_SIZE = 9
SHORT_SIZE = 6
FRAME_START = "01111111110"


def is_short(card_data: bytes) -> bool:
    return card_data[0] == 0


def to_frame(card_data: bytes) -> bytes:
    """Return the frame as Proxmark3 shows it: 12 bytes, or 8 for a short card"""
    count = SHORT_SIZE if is_short(card_data) else DATA_SIZE
    bits = FRAME_START + "0".join(f"{byte:08b}" for byte in card_data[:count])
    if not is_short(card_data):
        bits += "00000"
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def from_frame(frame: bytes) -> bytes:
    """Return the slot data for a frame of 8 or 12 bytes. Raises ValueError if it isn't a Securakey frame."""
    bits = "".join(f"{byte:08b}" for byte in frame)
    count = SHORT_SIZE if len(frame) == 8 else DATA_SIZE
    card_data = bytes(int(bits[11 + 9 * i :][:8], 2) for i in range(count))
    card_data = card_data.ljust(DATA_SIZE, b"\0")
    length = card_data[0] ^ 0x40
    if not is_short(card_data) and not 18 <= length <= 40:
        raise ValueError("not a Securakey frame")
    # Building the frame again shows a wrong preamble, marker or length
    if to_frame(card_data) != frame or (
        is_short(card_data) and frame[:4] != bytes.fromhex("7FC00000")
    ):
        raise ValueError("not a Securakey frame")
    return card_data


class Securakey(LFProtocol):
    tag_type = TagSpecificType.Securakey
    name = "securakey"
    title = "Securakey"

    def add_card_args(self, parser: argparse.ArgumentParser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument(
            "--raw",
            metavar="<hex>",
            help="The frame, as Proxmark3 shows it: 24 hex digits, or 16 for Securakey Short. "
            "The Chameleon can read back only the 26-bit, 32-bit and short forms",
        )
        group.add_argument(
            "--cn",
            type=int,
            metavar="<dec>",
            help="Card number of a Securakey Short card, 0 to 16777215",
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        if args.raw is not None:
            if not re.fullmatch(r"[0-9a-fA-F]{16}(?:[0-9a-fA-F]{8})?", args.raw):
                raise ArgsParserError(
                    "--raw must be 24 hex digits, or 16 for a short card"
                )
            try:
                return from_frame(bytes.fromhex(args.raw))
            except ValueError as e:
                raise ArgsParserError(f"--raw is {e}") from e
        if args.cn is not None:
            if not 0 <= args.cn <= 0xFFFFFF:
                raise ArgsParserError("--cn must be 0 to 16777215")
            return args.cn.to_bytes(SHORT_SIZE, "big").ljust(DATA_SIZE, b"\0")
        return None

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        # Building the card again from its frame shows data that the firmware refuses
        if len(card_data) != DATA_SIZE or from_frame(to_frame(card_data)) != card_data:
            raise ValueError("not a Securakey card")
        raw = ("Raw", to_frame(card_data).hex().upper())
        if is_short(card_data):
            fields = [
                ("Format", "Securakey Short"),
                ("Card", str(int.from_bytes(card_data[3:SHORT_SIZE], "big"))),
            ]
            # Proxmark3 leaves these bits out of the card number, and --cn can't set them
            if card_data[2]:
                fields.append(("Bits above card", f"0x{card_data[2]:02X}"))
            return [*fields, raw]
        length = card_data[0] & 0x3F
        wiegand = int.from_bytes(card_data[1:SHORT_SIZE], "big")
        return [
            ("Format", f"{length} bit"),
            ("FC", str((wiegand >> 17) & ((1 << (length - 18)) - 1))),
            ("Card", str((wiegand >> 1) & 0xFFFF)),
            raw,
        ]


PROTOCOL = Securakey()
