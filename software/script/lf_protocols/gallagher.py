"""
Gallagher (formerly Cardax) cards.

The slot holds the card's eight data bytes as the card sends them, scrambled with a substitution table.
"""

import argparse
import re
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol

# The table and the field positions are from Proxmark3's client/src/mifare/gallaghercore.c
SCRAMBLE = bytes.fromhex(
    "a3b080c6b2f45c6c81f1bbeb55673c051a0e61f622ceaa8fbd3b1f5e4404512e"
    "4d9a84eaf86674297f70d8317a6da40082b95fb416abffc239dc1965577c20fa"
    "5a4913d0fba89173b13318be217248b6dba05dcce61727e5d45342f3dd7b24ac"
    "2b581ea7e78640d3989771cb3a0f019b6e1bfc34a6da070cae37ca54fd26fe0a"
    "45a22ac4120df54f69e08a77603f9995d2383662b7327e79c046932fa5ba5baf"
    "521dc375cfd64c83e83d304ebc082d0906d9259e89f29688c18c940b28f04763"
    "d5b368569cf96f4150858b9d59bf9fe28e6a1123a1cdb57dc7a9c8efdf02b803"
    "6b353e2c76c9de1c4bd1ed14c5ade9644aec8df71043781587e4d792e1eee390"
)
DESCRAMBLE = bytes(SCRAMBLE.index(value) for value in range(256))

DATA_SIZE = 8


def pack(region: int, facility: int, card: int, issue: int) -> bytes:
    """Build the slot data from the four numbers Gallagher prints or programs."""
    for name, value, bits in (
        ("Region code", region, 4),
        ("Facility code", facility, 16),
        ("Card number", card, 24),
        ("Issue level", issue, 4),
    ):
        if not 0 <= value < 1 << bits:
            raise ValueError(f"{name} must be 0 to {(1 << bits) - 1}")
    plain = bytes(
        (
            card >> 16,
            (facility >> 4) & 0xFF,
            (card >> 3) & 0xFF,
            (card & 0x07) << 5 | region << 1,
            (card >> 11) & 0x1F,
            facility >> 12,
            0,
            (facility & 0x0F) << 4 | issue,
        )
    )
    return plain.translate(SCRAMBLE)


def unpack(data: bytes) -> dict:
    """Read the four numbers from the slot data."""
    if len(data) != DATA_SIZE:
        raise ValueError(f"Gallagher data must be {DATA_SIZE} bytes")
    plain = data.translate(DESCRAMBLE)
    return {
        "region": (plain[3] >> 1) & 0x0F,
        "facility": (plain[5] & 0x0F) << 12 | plain[1] << 4 | plain[7] >> 4,
        "card": plain[0] << 16
        | (plain[4] & 0x1F) << 11
        | plain[2] << 3
        | plain[3] >> 5,
        "issue": plain[7] & 0x0F,
    }


def crc(card_data: bytes) -> int:
    value = 0x2C
    for byte in card_data:
        value ^= byte
        for _ in range(8):
            value = (value << 1 ^ (0x07 if value & 0x80 else 0)) & 0xFF
    return value


def to_frame(card_data: bytes) -> bytes:
    """Return the 12-byte frame, as Proxmark3 shows it"""
    bits = f"{0x7FEA:016b}"
    for byte in card_data:
        bits += f"{byte:08b}{1 - (byte & 1)}"
    return int(bits, 2).to_bytes(11, "big") + bytes([crc(card_data)])


def from_frame(frame: bytes) -> bytes:
    """Return the slot data for a 12-byte frame. Raises ValueError if it isn't a Gallagher frame."""
    bits = "".join(f"{byte:08b}" for byte in frame)
    card_data = bytes(int(bits[16 + 9 * i : 24 + 9 * i], 2) for i in range(DATA_SIZE))
    if to_frame(card_data) != frame:
        raise ValueError("--raw is not a Gallagher frame")
    return card_data


class Gallagher(LFProtocol):
    tag_type = TagSpecificType.Gallagher
    name = "gallagher"
    title = "Gallagher"

    def add_card_args(self, parser: argparse.ArgumentParser):
        for option, text in (
            ("--rc", "Region code, 0 to 15 (A to P)"),
            ("--fc", "Facility code, 0 to 65535"),
            ("--cn", "Card number, 0 to 16777215"),
            ("--il", "Issue level, 0 to 15"),
        ):
            parser.add_argument(option, type=int, metavar="<dec>", help=text)
        parser.add_argument(
            "--raw",
            metavar="<hex>",
            help="The frame, as Proxmark3 shows it: 24 hex digits. Use it instead of the four numbers",
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        fields = [args.rc, args.fc, args.cn, args.il]
        try:
            if args.raw is not None:
                if fields != [None] * 4:
                    raise ArgsParserError("Give either --raw or the four numbers")
                if not re.fullmatch(r"[0-9a-fA-F]{24}", args.raw):
                    raise ArgsParserError("--raw must be 24 hex digits")
                return from_frame(bytes.fromhex(args.raw))
            if fields == [None] * 4:
                return None
            if None in fields:
                raise ArgsParserError("--rc, --fc, --cn and --il go together")
            return pack(*fields)
        except ValueError as e:
            raise ArgsParserError(str(e)) from e

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        fields = unpack(card_data)
        # Gallagher prints the region as a letter in front of the facility code: B123
        label = f"{chr(ord('A') + fields['region'])}{fields['facility']}"
        return [
            ("Region", str(fields["region"])),
            ("FC", f"{fields['facility']} ({label})"),
            ("Card", str(fields["card"])),
            ("Issue level", str(fields["issue"])),
            ("Raw", to_frame(card_data).hex().upper()),
        ]


PROTOCOL = Gallagher()
