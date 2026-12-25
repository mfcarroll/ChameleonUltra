"""
Noralsy cards.

The slot holds the first 9 of the frame's 12 bytes. The firmware adds the two checksum digits. The last two bytes are 0.
"""

import argparse
import re
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol

DATA_SIZE = 9
# The first four bytes of a new card. Proxmark3 writes the same ones. Some cards have 0x03 in the second byte.
HEADER = bytes.fromhex("BB0214FF")


def digits_xor(digits: str) -> str:
    value = 0
    for digit in digits:
        value ^= int(digit, 16)
    return f"{value:X}"


def to_frame(card_data: bytes) -> bytes:
    """Return the 12-byte frame, as Proxmark3 shows it"""
    digits = card_data.hex()
    digits += digits_xor(digits[8:])
    digits += digits_xor(digits)
    return bytes.fromhex(digits + "0000")


def from_frame(frame: bytes) -> bytes:
    """Return the slot data for a 12-byte frame. Raises ValueError if it isn't a Noralsy frame."""
    card_data = frame[:DATA_SIZE]
    if frame[DATA_SIZE + 1 :] != b"\0\0":
        raise ValueError("--raw must end in 0000: a slot can't hold those digits")
    if not frame.hex().startswith("bb0") or to_frame(card_data) != frame:
        raise ValueError("--raw is not a Noralsy frame")
    return card_data


def pack(card: int, year: int) -> bytes:
    if not 0 <= card <= 9999999:
        raise ValueError("--cn must be 0 to 9999999")
    if not 1961 <= year <= 2060:
        raise ValueError("--year must be 1961 to 2060")
    number = f"{card:07d}"
    return HEADER + bytes.fromhex(f"{number[:3]}{year % 100:02d}0{number[3:]}")


class Noralsy(LFProtocol):
    tag_type = TagSpecificType.Noralsy
    name = "noralsy"
    title = "Noralsy"

    def add_card_args(self, parser: argparse.ArgumentParser):
        parser.add_argument(
            "--cn", type=int, metavar="<dec>", help="Card number, 0 to 9999999"
        )
        parser.add_argument(
            "--year",
            type=int,
            metavar="<dec>",
            help="Year on the card, 1961 to 2060. The default is 2000",
        )
        parser.add_argument(
            "--raw",
            metavar="<hex>",
            help="The frame, as Proxmark3 shows it: 24 hex digits. Use it instead of --cn and --year",
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        try:
            if args.raw is not None:
                if args.cn is not None or args.year is not None:
                    raise ArgsParserError("Give either --raw or --cn and --year")
                if not re.fullmatch(r"[0-9a-fA-F]{24}", args.raw):
                    raise ArgsParserError("--raw must be 24 hex digits")
                return from_frame(bytes.fromhex(args.raw))
            if args.cn is None:
                if args.year is not None:
                    raise ArgsParserError("--year needs --cn")
                return None
            return pack(args.cn, 2000 if args.year is None else args.year)
        except ValueError as e:
            raise ArgsParserError(str(e)) from e

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        # Building the card again from its frame shows data that the firmware refuses
        if len(card_data) != DATA_SIZE or from_frame(to_frame(card_data)) != card_data:
            raise ValueError("not a Noralsy card")
        digits = card_data.hex().upper()
        year = digits[11:13]
        # A digit above 9 isn't BCD, so the numbers stay text
        century = "19" if year > "60" else "20"
        return [
            ("Card", (digits[8:11] + digits[14:18]).lstrip("0") or "0"),
            ("Year", century + year),
            ("Raw", to_frame(card_data).hex().upper()),
        ]


PROTOCOL = Noralsy()
