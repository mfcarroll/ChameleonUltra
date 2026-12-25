"""WatchNET card data: 63 data bits in 8 bytes. The first byte is the format's length in bits, then come the Wiegand
bits. Only the 55-bit format is known."""

from typing import NamedTuple, Optional

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol

DATA_BYTES = 8
FRAME_BYTES = 12
LENGTH_MIN = 26
LENGTH_MAX = 55
FACILITY_BITS = 21
CARD_BITS = 32


class WatchnetCard(NamedTuple):
    length: int
    wiegand: int
    facility: Optional[int]
    card: Optional[int]
    parity_ok: Optional[bool]


def _odd(value: int) -> int:
    return bin(value).count("1") & 1


def _parity(fields: int) -> int:
    """Returns the 55 Wiegand bits. Each parity bit covers 27 of the 53 field bits, and both cover the middle one."""
    even = _odd(fields >> 26)
    odd = 1 - _odd(fields & ((1 << 27) - 1))
    return even << 54 | fields << 1 | odd


def pack(facility: int, card: int) -> bytes:
    if not 0 <= facility < 1 << FACILITY_BITS:
        raise ValueError(f"The facility code must fit in {FACILITY_BITS} bits")
    if not 0 <= card < 1 << CARD_BITS:
        raise ValueError(f"The card number must fit in {CARD_BITS} bits")
    wiegand = _parity(facility << CARD_BITS | card)
    return bytes((55,)) + (wiegand << 1).to_bytes(7, "big")


def unpack(data: bytes) -> WatchnetCard:
    if len(data) != DATA_BYTES:
        raise ValueError(f"WatchNET data must be exactly {DATA_BYTES} bytes")
    length = data[0]
    if not LENGTH_MIN <= length <= LENGTH_MAX or data[-1] & 0x01:
        raise ValueError("Not WatchNET data")
    wiegand = int.from_bytes(data[1:], "big") >> (56 - length)
    if length != 55:
        return WatchnetCard(length, wiegand, None, None, None)
    fields = wiegand >> 1 & ((1 << 53) - 1)
    return WatchnetCard(
        length,
        wiegand,
        fields >> CARD_BITS,
        fields & ((1 << CARD_BITS) - 1),
        wiegand == _parity(fields),
    )


def to_frame(data: bytes) -> bytes:
    """Converts card data to the 12-byte frame that Proxmark3 prints as "Raw"."""
    unpack(data)
    bits = int.from_bytes(data, "big") >> 1
    frame = 0x1FE
    for shift in range(60, -1, -3):
        group = bits >> shift & 0x07
        frame = frame << 4 | group << 1 | 1 - _odd(group)
    return frame.to_bytes(FRAME_BYTES, "big")


def from_frame(frame: bytes) -> bytes:
    """Converts the 12-byte frame that Proxmark3 prints as "Raw" to card data."""
    if len(frame) != FRAME_BYTES:
        raise ValueError(f"A WatchNET frame must be exactly {FRAME_BYTES} bytes")
    value = int.from_bytes(frame, "big")
    if value >> 84 != 0x1FE:
        raise ValueError("A WatchNET frame starts with 1FE")
    bits = 0
    for shift in range(80, -1, -4):
        group = value >> shift & 0x0F
        if not _odd(group):
            raise ValueError("The WatchNET frame has a parity error")
        bits = bits << 3 | group >> 1
    data = (bits << 1).to_bytes(DATA_BYTES, "big")
    unpack(data)
    return data


class Watchnet(LFProtocol):
    tag_type = TagSpecificType.WatchNET
    name = "watchnet"
    title = "WatchNET"

    def add_card_args(self, parser):
        parser.add_argument("--fc", type=int, help="Facility code, 0-2097151")
        parser.add_argument("--cn", type=int, help="Card number, 0-4294967295")
        parser.add_argument(
            "--raw",
            metavar="<hex>",
            help="The whole 12-byte frame, as Proxmark3 prints it",
        )

    def card_from_args(self, args):
        if args.raw is None and args.fc is None and args.cn is None:
            return None
        try:
            if args.raw is not None:
                if args.fc is not None or args.cn is not None:
                    raise ArgsParserError("Give either --raw or --fc and --cn")
                return from_frame(bytes.fromhex(args.raw))
            if args.fc is None or args.cn is None:
                raise ArgsParserError("Give both --fc and --cn")
            return pack(args.fc, args.cn)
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


PROTOCOL = Watchnet()
