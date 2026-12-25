"""Indala 224-bit cards. Their fields aren't known, so a card is its raw frame."""

import argparse
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol, parse_hex

FRAME_BYTES = 28
FRAME_BITS = FRAME_BYTES * 8
PREAMBLE_BITS = 30
# The firmware refuses a frame with fewer ones, because Proxmark takes it for noise
MIN_ONES = 9


def check_frame(value: int):
    """Raise ValueError if the firmware would refuse this frame"""
    if value >> (FRAME_BITS - PREAMBLE_BITS) != 1 << (PREAMBLE_BITS - 1):
        raise ValueError("A 224-bit Indala frame starts with a 1 and 29 zeros")
    if bin(value).count("1") < MIN_ONES:
        raise ValueError(f"The frame must have at least {MIN_ONES} ones")


def from_raw(raw: str) -> bytes:
    """Return the slot data of a frame in hex, as Proxmark prints it"""
    value = int.from_bytes(parse_hex(raw, "--raw", FRAME_BYTES), "big")
    if value >> (FRAME_BITS - 33) == 0b101 << 30 | 1:
        # Proxmark looks for the 64-bit card's preamble first. It then prints such a frame from two bits before its start.
        value = value << 2 & (1 << FRAME_BITS) - 1 | 0b10
    try:
        check_frame(value)
    except ValueError as e:
        raise ArgsParserError(str(e)) from None
    return value.to_bytes(FRAME_BYTES, "big")


class Indala224(LFProtocol):
    tag_type = TagSpecificType.Indala224
    name = "indala224"
    title = "Indala 224-bit"

    def add_card_args(self, parser: argparse.ArgumentParser):
        parser.add_argument(
            "--raw", metavar="<hex>", help=f"The whole {FRAME_BYTES}-byte frame"
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        return None if args.raw is None else from_raw(args.raw)

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        if len(card_data) != FRAME_BYTES:
            raise ValueError(f"The card must have {FRAME_BYTES} bytes")
        check_frame(int.from_bytes(card_data, "big"))
        return [("Raw", card_data.hex().upper())]


PROTOCOL = Indala224()
