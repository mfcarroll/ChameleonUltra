"""Visa2000 cards. The slot holds the 32-bit card number, most significant byte first."""

import argparse
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol


def to_frame(card_data: bytes) -> bytes:
    """Return the 12-byte frame, as Proxmark3 shows it"""
    parity = 0
    checksum = 0
    for digit in card_data.hex():
        value = int(digit, 16)
        parity = parity << 1 | bin(value).count("1") % 2
        checksum ^= value
    return b"VIS2" + card_data + (parity << 4 | checksum).to_bytes(4, "big")


class Visa2000(LFProtocol):
    tag_type = TagSpecificType.Visa2000
    name = "visa2000"
    title = "Visa2000"

    def add_card_args(self, parser: argparse.ArgumentParser):
        parser.add_argument(
            "--cn", type=int, metavar="<dec>", help="Card number, 0 to 4294967295"
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        if args.cn is None:
            return None
        if not 0 <= args.cn <= 0xFFFFFFFF:
            raise ArgsParserError("--cn must be 0 to 4294967295")
        return args.cn.to_bytes(4, "big")

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        return [
            ("Card", str(int.from_bytes(card_data, "big"))),
            ("Raw", to_frame(card_data).hex().upper()),
        ]


PROTOCOL = Visa2000()
