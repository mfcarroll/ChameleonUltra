"""
LF card types that share the generic LF_PROTOCOL_* commands.

Each module in this package holds one card type and sets PROTOCOL to an instance of its LFProtocol subclass. The CLI
then adds the type's `lf <name> read`, `write` and `econfig` commands, and `hw slot list` shows its cards.
"""

import argparse
import importlib
import pkgutil
from typing import Union

from chameleon_enum import TagSpecificType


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
        """Return the card's fields as (label, value) pairs, in the order to show them"""
        raise NotImplementedError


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
