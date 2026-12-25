"""InstaFob key fobs. The slot holds the 4 bytes of card data that follow the fixed first 4 bytes."""

import argparse
import re
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol


class InstaFob(LFProtocol):
    tag_type = TagSpecificType.InstaFob
    name = "instafob"
    title = "InstaFob"

    def add_card_args(self, parser: argparse.ArgumentParser):
        parser.add_argument(
            "--id",
            metavar="<hex>",
            help="Card data, 8 hex digits. The Flipper shows it as Blk[2]",
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        if args.id is None:
            return None
        if not re.fullmatch(r"[0-9a-fA-F]{8}", args.id):
            raise ArgsParserError("--id must be 8 hex digits")
        return bytes.fromhex(args.id)

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        return [("ID", card_data.hex().upper())]


PROTOCOL = InstaFob()
