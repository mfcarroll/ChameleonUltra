"""
LF card types that share the generic LF_PROTOCOL_* commands.

Each module in this package holds one card type and sets PROTOCOL to an instance of its LFProtocol subclass. The CLI
then adds the type's `lf <name> read`, `write` and `econfig` commands, and `hw slot list` shows its cards.
"""

import argparse
import importlib
import pkgutil
import re
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError


class LFProtocol:
    """How the CLI shows one card type and builds its data"""

    tag_type: TagSpecificType
    # The command group: `lf <name>`
    name: str
    # The name shown to the user
    title: str

    def add_card_args(self, parser: argparse.ArgumentParser):
        """Add the options that describe a card. Don't make them required."""
        raise NotImplementedError

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        """
        Return the card data as the slot stores it, or None if the user gave no card options.
        Raise ArgsParserError if the options are incomplete or out of range.
        """
        raise NotImplementedError

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        """
        Return the card's fields as (label, value) pairs, in the order to show them. Raise ValueError if the data isn't a
        card of this type: a slot can hold data that the firmware couldn't load.
        """
        raise NotImplementedError

    def card_fields(self, card_data: bytes) -> list[tuple[str, str]]:
        """describe_card(), or the raw bytes if the data isn't a valid card"""
        try:
            return self.describe_card(card_data)
        except ValueError:
            return [
                (f"Not a valid {self.title} card", card_data.hex().upper() or "no data")
            ]


def parse_hex(value: str, option: str, length: int) -> bytes:
    """Convert a hex option of exactly `length` bytes. Raise ArgsParserError with the option's name if it's wrong."""
    if not re.fullmatch(rf"[0-9a-fA-F]{{{2 * length}}}", value):
        raise ArgsParserError(f"{option} must be exactly {2 * length} hex digits")
    return bytes.fromhex(value)


def load_protocols() -> dict[TagSpecificType, LFProtocol]:
    """Import every module in this package and return their PROTOCOL objects by tag type"""
    protocols = {}
    for module_info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        module = importlib.import_module(f"{__name__}.{module_info.name}")
        protocol = module.PROTOCOL
        if protocol.tag_type in protocols:
            raise ValueError(f"Two modules define {protocol.tag_type!r}")
        protocols[protocol.tag_type] = protocol
    return protocols
