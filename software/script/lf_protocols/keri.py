"""Keri cards, both Internal ID and MS"""

import argparse
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol

INTERNAL_ID_MAX = 0x7FFFFFFF
MS_FC_MAX = 31
MS_CN_MAX = 0x3FFFFF

# The bit of the internal ID that holds each bit of the MS card number and facility code, bit 0 first
CN_BITS = (14, 21, 26, 28, 20, 7, 9, 15, 12, 29, 16, 19, 5, 4, 27, 17, 8, 11, 23, 25, 6, 10)  # fmt: skip
FC_BITS = (13, 30, 18, 22, 24)


def pack_internal(internal_id: int) -> bytes:
    """Return the slot data of an Internal ID card"""
    if not 0 <= internal_id <= INTERNAL_ID_MAX:
        raise ArgsParserError(f"The internal ID must be 0-{INTERNAL_ID_MAX}")
    return (internal_id | 1 << 31).to_bytes(4, "big")


def pack_ms(fc: int, cn: int) -> bytes:
    """Return the slot data of an MS card"""
    if not 0 <= fc <= MS_FC_MAX:
        raise ArgsParserError(f"FC must be 0-{MS_FC_MAX}")
    if not 0 <= cn <= MS_CN_MAX:
        raise ArgsParserError(f"CN must be 0-{MS_CN_MAX}")
    value = 1 << 3
    for i, bit in enumerate(CN_BITS):
        value |= (cn >> i & 1) << bit
    for i, bit in enumerate(FC_BITS):
        value |= (fc >> i & 1) << bit
    # Bit 0 is odd parity over bits 4, 6, up to 30. Bit 1 is even parity over bits 5, 7, up to 29.
    parity = 1
    for shift in range(4, 32, 2):
        parity ^= value >> shift & 3
    return (value | parity | 1 << 31).to_bytes(4, "big")


def unpack_ms(card_data: bytes) -> tuple[int, int]:
    """Return the facility code and card number of an MS card. They mean nothing for an Internal ID card."""
    value = int.from_bytes(card_data, "big")
    cn = sum((value >> bit & 1) << i for i, bit in enumerate(CN_BITS))
    fc = sum((value >> bit & 1) << i for i, bit in enumerate(FC_BITS))
    return fc, cn


class Keri(LFProtocol):
    tag_type = TagSpecificType.Keri
    name = "keri"
    title = "Keri"

    def add_card_args(self, parser: argparse.ArgumentParser):
        parser.add_argument(
            "--id",
            type=int,
            metavar="<dec>",
            help=f"Internal ID, 0-{INTERNAL_ID_MAX}, for an Internal ID card",
        )
        parser.add_argument(
            "--fc",
            type=int,
            metavar="<dec>",
            help=f"Facility code, 0-{MS_FC_MAX}, for an MS card",
        )
        parser.add_argument(
            "--cn",
            type=int,
            metavar="<dec>",
            help=f"Card number, 0-{MS_CN_MAX}, for an MS card",
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        if args.id is None and args.fc is None and args.cn is None:
            return None
        if args.id is not None:
            if args.fc is not None or args.cn is not None:
                raise ArgsParserError("Give either --id, or --fc and --cn")
            return pack_internal(args.id)
        if args.fc is None or args.cn is None:
            raise ArgsParserError("An MS card needs both --fc and --cn")
        return pack_ms(args.fc, args.cn)

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        if len(card_data) != 4 or not card_data[0] & 0x80:
            raise ValueError("The first bit of the internal ID must be 1")
        internal_id = int.from_bytes(card_data, "big") & INTERNAL_ID_MAX
        fc, cn = unpack_ms(card_data)
        # No field says whether it is an Internal ID or an MS card. As in Proxmark, show both without checking the MS parity.
        return [("Internal ID", str(internal_id)), ("As MS", f"FC {fc}, Card {cn}")]


PROTOCOL = Keri()
