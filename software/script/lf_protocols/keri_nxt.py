"""Keri NXT card data: the 12 bytes after the frame's fixed start. Their fields aren't known."""

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol, parse_hex

PREAMBLE = bytes((0x00, 0x01, 0x01, 0x01))
DATA_BYTES = 12
FRAME_BYTES = len(PREAMBLE) + DATA_BYTES


def is_pyramid(frame: bytes) -> bool:
    """The twin of keri_nxt_is_pyramid() in the firmware"""
    crc = 0
    for byte in frame[2:15]:
        crc ^= byte
        for _ in range(8):
            crc = crc >> 1 ^ (0x8C if crc & 1 else 0)
    return crc == frame[15] and all(bin(byte).count("1") % 2 for byte in frame[1:15])


def from_frame(frame: bytes) -> bytes:
    """Converts the 16-byte frame that Proxmark3 prints as "Raw" to card data."""
    if len(frame) != FRAME_BYTES:
        raise ValueError(f"A Keri NXT frame must be exactly {FRAME_BYTES} bytes")
    if frame[: len(PREAMBLE)] != PREAMBLE:
        raise ValueError(f"A Keri NXT frame starts with {PREAMBLE.hex()}")
    if not any(frame[len(PREAMBLE) :]):
        raise ValueError("The Keri NXT frame holds no data")
    if is_pyramid(frame):
        raise ValueError("This is a Farpointe Pyramid frame, not a Keri NXT one")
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
            return from_frame(parse_hex(args.raw, "--raw", FRAME_BYTES))
        except ValueError as error:
            raise ArgsParserError(str(error)) from None

    def describe_card(self, card_data):
        frame = to_frame(card_data)
        from_frame(frame)
        return [("Raw", frame.hex().upper())]


PROTOCOL = KeriNxt()
