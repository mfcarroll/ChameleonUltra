"""AWID card data: 66 data bits in 9 bytes. The first byte is the format's length in bits, then come the Wiegand bits."""

from typing import NamedTuple, Optional

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol

DATA_BYTES = 9
FRAME_BYTES = 12
DATA_BITS = 66
LENGTH_MIN = 26
LENGTH_MAX = DATA_BITS - 8

# Where Proxmark3 finds the facility code and the card number in the Wiegand bits: (start, count) of each
FIELDS = {
    26: ((1, 8), (9, 16)),
    34: ((1, 8), (9, 24)),
    36: ((6, 11), (17, 18)),
    37: ((1, 13), (14, 18)),
    40: ((1, 6), (7, 32)),
    50: ((1, 16), (17, 32)),
}
# The formats whose every bit is known: even parity, facility code, card number, odd parity
PACKED = (26, 34, 40, 50)


class AwidCard(NamedTuple):
    length: int
    wiegand: int
    facility: Optional[int]
    card: Optional[int]
    parity_ok: Optional[bool]


def _odd(value: int) -> int:
    return bin(value).count("1") & 1


def _parity(length: int, fields: int) -> int:
    """Returns the Wiegand bits for a format in PACKED. Each parity bit covers half of the fields."""
    half = (length - 2) // 2
    even = _odd(fields >> half)
    odd = 1 - _odd(fields & ((1 << half) - 1))
    return even << (length - 1) | fields << 1 | odd


def pack(length: int, facility: int, card: int) -> bytes:
    if length not in PACKED:
        raise ValueError(f"The AWID format must be one of {PACKED}")
    (_, facility_bits), (_, card_bits) = FIELDS[length]
    if not 0 <= facility < 1 << facility_bits:
        raise ValueError(f"The facility code must fit in {facility_bits} bits")
    if not 0 <= card < 1 << card_bits:
        raise ValueError(f"The card number must fit in {card_bits} bits")
    wiegand = _parity(length, facility << card_bits | card)
    return bytes((length,)) + (wiegand << (64 - length)).to_bytes(8, "big")


def unpack(data: bytes) -> AwidCard:
    if len(data) != DATA_BYTES:
        raise ValueError(f"AWID data must be exactly {DATA_BYTES} bytes")
    length = data[0]
    if not LENGTH_MIN <= length <= LENGTH_MAX or data[-1] & 0x3F:
        raise ValueError("Not AWID data")
    wiegand = int.from_bytes(data[1:], "big") >> (64 - length)
    if length not in FIELDS:
        return AwidCard(length, wiegand, None, None, None)
    facility, card = (
        wiegand >> (length - start - count) & ((1 << count) - 1)
        for start, count in FIELDS[length]
    )
    parity_ok = None
    if length in PACKED:
        fields = wiegand >> 1 & ((1 << (length - 2)) - 1)
        parity_ok = wiegand == _parity(length, fields)
    return AwidCard(length, wiegand, facility, card, parity_ok)


def to_frame(data: bytes) -> bytes:
    """Converts card data to the 12-byte frame that Proxmark3 prints as "Raw"."""
    unpack(data)
    bits = int.from_bytes(data, "big") >> (DATA_BYTES * 8 - DATA_BITS)
    frame = 0x01
    for shift in range(DATA_BITS - 3, -1, -3):
        group = bits >> shift & 0x07
        frame = frame << 4 | group << 1 | 1 - _odd(group)
    return frame.to_bytes(FRAME_BYTES, "big")


def from_frame(frame: bytes) -> bytes:
    """Converts the 12-byte frame that Proxmark3 prints as "Raw" to card data."""
    if len(frame) != FRAME_BYTES:
        raise ValueError(f"An AWID frame must be exactly {FRAME_BYTES} bytes")
    if frame[0] != 0x01:
        raise ValueError("An AWID frame starts with 01")
    bits = 0
    for group in (nibble for byte in frame[1:] for nibble in (byte >> 4, byte & 0x0F)):
        if not _odd(group):
            raise ValueError("The AWID frame has a parity error")
        bits = bits << 3 | group >> 1
    data = (bits << (DATA_BYTES * 8 - DATA_BITS)).to_bytes(DATA_BYTES, "big")
    unpack(data)
    return data


class Awid(LFProtocol):
    tag_type = TagSpecificType.AWID
    name = "awid"
    title = "AWID"

    def add_card_args(self, parser):
        parser.add_argument(
            "--fmt",
            type=int,
            choices=PACKED,
            help="Card format, in bits (default: 26)",
        )
        parser.add_argument("--fc", type=int, help="Facility code")
        parser.add_argument("--cn", type=int, help="Card number")
        parser.add_argument(
            "--raw",
            metavar="<hex>",
            help="The whole 12-byte frame, as Proxmark3 prints it. Use it for the other formats",
        )

    def card_from_args(self, args):
        fields = (args.fmt, args.fc, args.cn)
        if args.raw is None and fields == (None, None, None):
            return None
        try:
            if args.raw is not None:
                if fields != (None, None, None):
                    raise ArgsParserError("Give either --raw or --fmt, --fc and --cn")
                return from_frame(bytes.fromhex(args.raw))
            if args.fc is None or args.cn is None:
                raise ArgsParserError("Give both --fc and --cn")
            return pack(args.fmt or 26, args.fc, args.cn)
        except ValueError as error:
            raise ArgsParserError(str(error)) from None

    def describe_card(self, card_data):
        card = unpack(card_data)
        fields = [("Format", f"{card.length} bits")]
        if card.facility is not None:
            fields += [("FC", str(card.facility)), ("Card", str(card.card))]
        fields.append(("Wiegand", f"{card.wiegand:X}"))
        if card.parity_ok is not None:
            fields.append(("Parity", "ok" if card.parity_ok else "wrong"))
        fields.append(("Raw", to_frame(card_data).hex().upper()))
        return fields


PROTOCOL = Awid()
