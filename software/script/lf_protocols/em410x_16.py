"""EM410x cards at RF/16. The slot holds the 5-byte ID. The class also serves em410x_32.py."""

import argparse
import re
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol


class EM410xRate(LFProtocol):
    def __init__(self, tag_type: TagSpecificType, rate: int):
        self.tag_type = tag_type
        self.name = f"em410x_{rate}"
        self.title = f"EM410x RF/{rate}"

    def add_card_args(self, parser: argparse.ArgumentParser):
        parser.add_argument("--id", metavar="<hex>", help="Card ID, 10 hex digits")

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        if args.id is None:
            return None
        if not re.fullmatch(r"[0-9a-fA-F]{10}", args.id):
            raise ArgsParserError("--id must be 10 hex digits")
        return bytes.fromhex(args.id)

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        return [("ID", card_data.hex().upper())]


PROTOCOL = EM410xRate(TagSpecificType.EM410X_16, 16)
