"""FDX-B animal tags (ISO 11784 and 11785)"""

import argparse
import re
from typing import NamedTuple, Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol, parse_hex

DATA_SIZE = 13
COUNTRY_MAX = 0x3FF
NATIONAL_MAX = 0x3FFFFFFFFF


class Card(NamedTuple):
    country: int
    national: int
    animal: int
    data_block: int
    # The fields that only --raw can set, by the name to show
    others: dict[str, int]
    trailer: int


def reverse_bits(data: bytes) -> bytes:
    """Reverse the bits of each byte. Proxmark prints the bytes in the order sent, where the least significant bit is
    first, and the slot stores them the other way round."""
    return bytes(int(f"{byte:08b}"[::-1], 2) for byte in data)


def crc16_kermit(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = crc >> 1 ^ (0x8408 if crc & 1 else 0)
    return crc


def pack(
    country: int, national: int, animal: int = 1, extended: Union[int, None] = None
) -> bytes:
    """Return the slot data of a tag. Extended data goes into the trailer and sets the data block flag."""
    if not 0 <= country <= COUNTRY_MAX:
        raise ArgsParserError(f"--country must be 0-{COUNTRY_MAX}")
    if not 0 <= national <= NATIONAL_MAX:
        raise ArgsParserError(f"--national must be 0-{NATIONAL_MAX}")
    data_block = 0 if extended is None else 1
    code = national | country << 38 | data_block << 48 | animal << 63
    code_bytes = code.to_bytes(8, "little")
    return (
        code_bytes
        + crc16_kermit(code_bytes).to_bytes(2, "little")
        + (extended or 0).to_bytes(3, "little")
    )


def unpack(card_data: bytes) -> Card:
    """Return the fields of a tag. Raise ValueError if the firmware would refuse the data."""
    if len(card_data) != DATA_SIZE:
        raise ValueError(f"The tag must have {DATA_SIZE} bytes")
    if not crc_ok(card_data):
        raise ValueError("The CRC is wrong")
    code = int.from_bytes(card_data[:8], "little")
    return Card(
        country=code >> 38 & COUNTRY_MAX,
        national=code & NATIONAL_MAX,
        animal=code >> 63,
        data_block=code >> 48 & 1,
        others={
            "RUDI bit": code >> 49 & 1,
            "Start digit": code >> 50 & 7,
            "Reserved": code >> 53 & 3,
            "User info": code >> 55 & 0x1F,
            "Retagging": code >> 60 & 7,
        },
        trailer=int.from_bytes(card_data[10:], "little"),
    )


def crc_ok(card_data: bytes) -> bool:
    return crc16_kermit(card_data[:8]) == int.from_bytes(card_data[8:10], "little")


def from_raw(raw: str) -> bytes:
    """Return the slot data of the bytes that Proxmark prints as "Raw"."""
    sent = parse_hex(raw, "--raw", DATA_SIZE)
    card_data = reverse_bits(sent)
    if crc_ok(card_data):
        return card_data
    if crc_ok(sent):
        raise ArgsParserError("--raw has the bits of each byte in reverse order")
    raise ArgsParserError("The CRC in --raw is wrong")


class FDXB(LFProtocol):
    tag_type = TagSpecificType.FDXB
    name = "fdxb"
    title = "FDX-B"

    def add_card_args(self, parser: argparse.ArgumentParser):
        parser.add_argument(
            "--country",
            type=int,
            metavar="<dec>",
            help=f"Country or manufacturer code, 0-{COUNTRY_MAX}. 999 is for tests",
        )
        parser.add_argument(
            "--national",
            type=int,
            metavar="<dec>",
            help=f"National code, 0-{NATIONAL_MAX}",
        )
        parser.add_argument(
            "--animal", type=int, choices=(0, 1), help="Animal flag. Default: 1"
        )
        parser.add_argument(
            "--extended",
            metavar="<hex>",
            help="Extended data, up to 6 hex digits. This also sets the data block flag",
        )
        parser.add_argument(
            "--raw",
            nargs="+",
            metavar="<hex>",
            help='The 13 bytes that Proxmark prints as "Raw", instead of the other options',
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        fields = (args.country, args.national, args.animal, args.extended)
        if args.raw is not None:
            if fields != (None,) * 4:
                raise ArgsParserError("Give either --raw, or --country and --national")
            # The CLI splits a command at every space, also inside quotes
            return from_raw("".join(args.raw))
        if fields == (None,) * 4:
            return None
        if args.country is None or args.national is None:
            raise ArgsParserError("Give --country and --national together")
        extended = None
        if args.extended is not None:
            if not re.fullmatch(r"[0-9a-fA-F]{1,6}", args.extended):
                raise ArgsParserError("--extended must be 1 to 6 hex digits")
            extended = int(args.extended, 16)
        animal = 1 if args.animal is None else args.animal
        return pack(args.country, args.national, animal, extended)

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        card = unpack(card_data)
        fields = [
            ("Animal code", f"{card.country:03d} {card.national:012d}"),
            ("Animal flag", str(card.animal)),
        ]
        if card.data_block:
            fields.append(("Extended data", f"{card.trailer:06X}"))
        elif card.trailer:
            fields.append(("Trailer", f"{card.trailer:06X} (needs --raw)"))
        fields += [
            (name, f"{value} (needs --raw)")
            for name, value in card.others.items()
            if value
        ]
        return [*fields, ("Raw", reverse_bits(card_data).hex().upper())]


PROTOCOL = FDXB()
