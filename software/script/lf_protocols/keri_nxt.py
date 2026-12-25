"""Keri NXT card data: the 12 bytes after the frame's fixed start. Their fields aren't known."""

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol

PREAMBLE = bytes((0x00, 0x01, 0x01, 0x01))
DATA_BYTES = 12
FRAME_BYTES = len(PREAMBLE) + DATA_BYTES


def from_frame(frame: bytes) -> bytes:
    """Converts the 16-byte frame that Proxmark3 prints as "Raw" to card data."""
    if len(frame) != FRAME_BYTES:
        raise ValueError(f"A Keri NXT frame must be exactly {FRAME_BYTES} bytes")
    if frame[: len(PREAMBLE)] != PREAMBLE:
        raise ValueError(f"A Keri NXT frame starts with {PREAMBLE.hex()}")
    if not any(frame[len(PREAMBLE) :]):
        raise ValueError("The Keri NXT frame holds no data")
    return frame[len(PREAMBLE) :]


def to_frame(data: bytes) -> bytes:
    if len(data) != DATA_BYTES:
        raise ValueError(f"Keri NXT data must be exactly {DATA_BYTES} bytes")
    return PREAMBLE + data


class KeriNxt(LFProtocol):
    tag_type = TagSpecificType.KeriNXT
    name = "kerinxt"
    title = "Keri NXT"

    def add_card_args(self, parser):
        parser.add_argument(
            "--raw",
            metavar="<hex>",
            help="The whole 16-byte frame, as Proxmark3 prints it",
        )

    def card_from_args(self, args):
        if args.raw is None:
            return None
        try:
            return from_frame(bytes.fromhex(args.raw))
        except ValueError as error:
            raise ArgsParserError(str(error)) from None

    def describe_card(self, card_data):
        return [("Raw", to_frame(card_data).hex().upper())]


PROTOCOL = KeriNxt()
