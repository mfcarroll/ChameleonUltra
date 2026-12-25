"""Nedap cards"""

import argparse
import re
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol

DATA_SIZE = 12
SECOND_PART_SIZE = 5
SHORT_BITS, LONG_BITS = 64, 128
SUBTYPE_MAX = 15
DEFAULT_SUBTYPE = 5
# These subtypes have a card number of six digits and a shorter customer code
SIX_DIGIT_SUBTYPES = range(8, 12)
# What follows the card number in a long card's second part. Both valid sample cards in Proxmark's source have these bytes.
LONG_END = bytes([0x71, 0x40])

DIGIT_CODES = (8, 2, 1, 12, 4, 5, 10, 13, 0, 9)


def crc16_xmodem(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (crc << 1 ^ (0x1021 if crc & 0x8000 else 0)) & 0xFFFF
    return crc


def limits(subtype: int) -> tuple[int, int]:
    """The largest customer code and card number"""
    return (255, 999999) if subtype in SIX_DIGIT_SUBTYPES else (4095, 99999)


def format_cn(subtype: int, cn: int) -> str:
    return f"{cn:0{len(str(limits(subtype)[1]))}d}"


def second_part(cn: int, end: bytes = LONG_END) -> bytes:
    """The second part of a long card: the card number with its last digits first, then two more bytes"""
    return bytes.fromhex(f"{cn:06d}")[::-1] + end


def second_number(part: bytes) -> str:
    """The card number in the second part, as six digits"""
    return part[2::-1].hex()


def pack(subtype: int, customer: int, cn: int, second: bytes = b"") -> bytes:
    """Return the slot data of a card. A long card gives its second part in `second`."""
    if not 0 <= subtype <= SUBTYPE_MAX:
        raise ArgsParserError(f"--st must be 0-{SUBTYPE_MAX}")
    customer_max, cn_max = limits(subtype)
    if not 0 <= customer <= customer_max:
        raise ArgsParserError(f"--cc must be 0-{customer_max} for subtype {subtype}")
    if not 0 <= cn <= cn_max:
        raise ArgsParserError(f"--cn must be 0-{cn_max} for subtype {subtype}")
    return (
        bytes([LONG_BITS if second else SHORT_BITS, subtype])
        + customer.to_bytes(2, "big")
        + cn.to_bytes(3, "big")
        + (second or bytes(SECOND_PART_SIZE))
    )


def unpack(card_data: bytes) -> tuple[int, int, int, bytes]:
    """Return what pack() takes. Raise ValueError if the firmware would refuse the data."""
    if len(card_data) != DATA_SIZE:
        raise ValueError(f"The card must have {DATA_SIZE} bytes")
    second = card_data[7:] if card_data[0] == LONG_BITS else b""
    fields = (
        card_data[1],
        int.from_bytes(card_data[2:4], "big"),
        int.from_bytes(card_data[4:7], "big"),
        second,
    )
    try:
        valid = pack(*fields) == card_data
    except ArgsParserError as e:
        raise ValueError(str(e)) from e
    if not valid:
        raise ValueError("The card length or the second part is wrong")
    first_digit = r"\d" if fields[0] in SIX_DIGIT_SUBTYPES else "0"
    if second and not re.fullmatch(first_digit + r"\d{5}", second_number(second)):
        raise ValueError("The second card number has a wrong digit")
    return fields


def to_frame(card_data: bytes) -> bytes:
    """Return the frame of valid slot data"""
    subtype, customer, cn, second = unpack(card_data)
    # Each digit moves its code on from the one before. The customer code sets the start.
    position = customer % 8 + 6
    codes = []
    for digit in format_cn(subtype, cn):
        position = (position + 1 + int(digit)) % 10
        codes.append(f"{DIGIT_CODES[position]:04b}")
    if subtype in SIX_DIGIT_SUBTYPES:
        # The first digit's code sits inside the customer code
        customer_bits = f"{customer >> 4:04b}{codes.pop(0)}{customer & 15:04b}"
    else:
        customer_bits = f"{customer:012b}"
    head = f"{subtype:04b}{customer_bits}"
    checksum = crc16_xmodem(int("1100" + head + "".join(codes), 2).to_bytes(5, "big"))
    checks = [f"{int(nibble, 16):04b}" for nibble in f"{checksum:04X}"]
    pairs = "".join(check + code for check, code in zip(checks, codes[1:]))
    bits = "11111111100" + head + codes[0] + pairs
    bits += str(bits.count("1") % 2)
    if second:
        check = f"{crc16_xmodem(second):016b}"
        bits += "".join(f"0{byte:08b}" for byte in second)
        bits += f"00{check[:7]}0{check[7:]}"
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def from_raw(raw: str) -> bytes:
    """Return the slot data of a frame in hex, as Proxmark prints it"""
    if not re.fullmatch(r"([0-9a-fA-F]{16}){1,2}", raw):
        raise ArgsParserError(
            "--raw must be exactly 16 hex digits, or 32 for a long card"
        )
    frame = bytes.fromhex(raw)
    # A tag with room for a long card can hold a short one twice
    if frame[:8] == frame[8:]:
        frame = frame[:8]
    bits = "".join(f"{byte:08b}" for byte in frame)
    subtype = int(bits[11:15], 2)
    customer = int(bits[15:27], 2)
    digit_places = [*range(27, 63, 8)]
    if subtype in SIX_DIGIT_SUBTYPES:
        customer = customer >> 4 & 0xF0 | customer & 0x0F
        digit_places.insert(0, 19)
    try:
        positions = [
            DIGIT_CODES.index(int(bits[pos : pos + 4], 2)) for pos in digit_places
        ]
    except ValueError:
        raise ArgsParserError("--raw has a wrong digit in its card number") from None
    cn = 0
    previous = customer % 8 + 6
    for position in positions:
        cn = cn * 10 + (position - previous - 1) % 10
        previous = position
    second = b""
    if len(bits) == LONG_BITS:
        places = range(65, 65 + 9 * SECOND_PART_SIZE, 9)
        second = bytes(int(bits[pos : pos + 8], 2) for pos in places)
    card_data = pack(subtype, customer, cn, second)
    try:
        valid = to_frame(card_data) == frame
    except ValueError as e:
        raise ArgsParserError(f"--raw: {e}") from e
    if not valid:
        raise ArgsParserError(
            "--raw isn't a Nedap frame: a fixed bit, the parity bit or a checksum is wrong"
        )
    return card_data


class Nedap(LFProtocol):
    tag_type = TagSpecificType.Nedap
    name = "nedap"
    title = "Nedap"

    def add_card_args(self, parser: argparse.ArgumentParser):
        parser.add_argument(
            "--st",
            type=int,
            metavar="<dec>",
            help=f"Subtype, 0-{SUBTYPE_MAX}. Default: {DEFAULT_SUBTYPE}",
        )
        parser.add_argument(
            "--cc",
            type=int,
            metavar="<dec>",
            help="Customer code, 0-4095, or 0-255 for subtypes 8-11",
        )
        parser.add_argument(
            "--cn",
            type=int,
            metavar="<dec>",
            help="Card number, 0-99999, or 0-999999 for subtypes 8-11",
        )
        parser.add_argument(
            "--long",
            action="store_true",
            help="Make a 128-bit card instead of a 64-bit one",
        )
        parser.add_argument(
            "--raw",
            metavar="<hex>",
            help="The whole 8 or 16-byte frame, instead of the other options",
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        others = (args.st, args.cc, args.cn, args.long or None)
        if args.raw is not None:
            if others != (None,) * 4:
                raise ArgsParserError("Give either --raw, or --cc and --cn")
            return from_raw(args.raw)
        if others == (None,) * 4:
            return None
        if args.cc is None or args.cn is None:
            raise ArgsParserError("Give --cc and --cn together")
        subtype = DEFAULT_SUBTYPE if args.st is None else args.st
        card_data = pack(subtype, args.cc, args.cn)
        if args.long:
            return pack(subtype, args.cc, args.cn, second_part(args.cn))
        return card_data

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        subtype, customer, cn, second = unpack(card_data)
        fields = [
            ("Card", format_cn(subtype, cn)),
            ("Customer code", str(customer)),
            ("Subtype", str(subtype)),
            ("Length", f"{card_data[0]} bits"),
        ]
        # The other options can't set these two
        if second and int(second_number(second)) != cn:
            fields.append(
                (
                    "Second card number",
                    f"{format_cn(subtype, int(second_number(second)))} (needs --raw)",
                )
            )
        if second and second[3:] != LONG_END:
            fields.append(("Last bytes", f"{second[3:].hex().upper()} (needs --raw)"))
        return [*fields, ("Raw", to_frame(card_data).hex().upper())]


PROTOCOL = Nedap()
