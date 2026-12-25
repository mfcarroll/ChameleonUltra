"""Trovan animal ID tags"""

import argparse
import re
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol

ID_MAX = 0x7FFFFFFFFF


def parse_id(text: str) -> bytes:
    """Return the slot data of an ID, with or without dashes between its digits"""
    digits = text.replace("-", "")
    if not re.fullmatch("[0-9A-Fa-f]{10}", digits):
        raise ArgsParserError("The ID must be 10 hex digits")
    if int(digits, 16) > ID_MAX:
        raise ArgsParserError("The ID has 39 bits, so its first digit must be 0-7")
    return bytes.fromhex(digits)


class Trovan(LFProtocol):
    tag_type = TagSpecificType.Trovan
    name = "trovan"
    title = "Trovan"

    def add_card_args(self, parser: argparse.ArgumentParser):
        parser.add_argument(
            "--id",
            nargs="+",
            metavar="<hex>",
            help="Animal ID, 10 hex digits, with or without dashes (00-1234-5678)",
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        # The CLI splits a command at every space, also inside quotes
        return None if args.id is None else parse_id("".join(args.id))

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        if len(card_data) != 5 or card_data[0] & 0x80:
            raise ValueError("The ID must have 39 bits")
        digits = card_data.hex().upper()
        return [("Animal ID", f"{digits[:2]}-{digits[2:6]}-{digits[6:]}")]


PROTOCOL = Trovan()
