"""G-Prox II cards, also sold as Guardall"""

import argparse
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol, parse_hex

DATA_SIZE = 9
FRAME_BITS = 96
PREAMBLE = "111110"
PROFILE = 0x0100
DEFAULT_FORMAT = 26

# Card length: the bits of the facility code and of the card number
FORMATS = {26: (8, 16), 36: (14, 20), 40: (8, 30)}


def reverse_byte(value: int) -> int:
    return int(f"{value:08b}"[::-1], 2)


def add_parity(bits: str) -> str:
    """Put an even parity bit for the first half in front, and an odd one for the second half at the end"""
    half = len(bits) // 2
    even = bits[:half].count("1") % 2
    odd = 1 - bits[half:].count("1") % 2
    return f"{even}{bits}{odd}"


def pack(key: int, length: int, fc: int, cn: int) -> bytes:
    """Return the slot data of a card"""
    fc_bits, cn_bits = FORMATS[length]
    fc_max, cn_max = (1 << fc_bits) - 1, (1 << cn_bits) - 1
    if not 0 <= key <= 0xFF:
        raise ArgsParserError("--xor must be 0-255")
    if not 0 <= fc <= fc_max:
        raise ArgsParserError(f"FC must be 0-{fc_max} for a {length}-bit card")
    if not 0 <= cn <= cn_max:
        raise ArgsParserError(f"CN must be 0-{cn_max} for a {length}-bit card")
    wiegand = add_parity(f"{fc:0{fc_bits}b}{cn:0{cn_bits}b}")
    return (
        bytes([key, length << 2])
        + PROFILE.to_bytes(2, "big")
        + int(wiegand.ljust(40, "0"), 2).to_bytes(5, "big")
    )


def unpack(card_data: bytes) -> tuple[int, int, int]:
    """Return the card length, the facility code and the card number. Raise ValueError if the firmware would refuse the
    data."""
    if len(card_data) != DATA_SIZE:
        raise ValueError(f"The card must have {DATA_SIZE} bytes")
    length = card_data[1] >> 2
    if length not in FORMATS:
        raise ValueError(f"The card has {length} bits, not 26, 36 or 40")
    wiegand = f"{int.from_bytes(card_data[4:], 'big'):040b}"[:length]
    fields = wiegand[1:-1]
    # The firmware doesn't check the parity of a 40-bit card either
    if length != 40 and add_parity(fields) != wiegand:
        raise ValueError("The parity is wrong")
    fc_bits = FORMATS[length][0]
    return length, int(fields[:fc_bits], 2), int(fields[fc_bits:], 2)


def to_frame(card_data: bytes) -> bytes:
    key = card_data[0]
    air = bytes([key]) + bytes(byte ^ key for byte in card_data[1:])
    bits = "".join(f"{reverse_byte(byte):08b}" for byte in air)
    frame = PREAMBLE + "".join(f"{bits[i : i + 4]}0" for i in range(0, len(bits), 4))
    return int(frame, 2).to_bytes(FRAME_BITS // 8, "big")


def from_raw(raw: str) -> bytes:
    """Return the slot data of a frame in hex, as Proxmark prints it"""
    frame = parse_hex(raw, "--raw", FRAME_BITS // 8)
    bits = f"{int.from_bytes(frame, 'big'):0{FRAME_BITS}b}"[len(PREAMBLE) :]
    data_bits = "".join(bits[i : i + 4] for i in range(0, len(bits), 5))
    air = [reverse_byte(byte) for byte in int(data_bits, 2).to_bytes(DATA_SIZE, "big")]
    card_data = bytes([air[0]] + [byte ^ air[0] for byte in air[1:]])
    if to_frame(card_data) != frame:
        raise ArgsParserError("--raw isn't a G-Prox II frame")
    try:
        unpack(card_data)
    except ValueError as e:
        raise ArgsParserError(f"--raw: {e}") from e
    return card_data


class GProxII(LFProtocol):
    tag_type = TagSpecificType.GProxII
    name = "gproxii"
    title = "G-Prox II"

    def add_card_args(self, parser: argparse.ArgumentParser):
        parser.add_argument(
            "--xor", type=int, metavar="<dec>", help="The installation's key, 0-255"
        )
        parser.add_argument(
            "--fmt",
            type=int,
            choices=list(FORMATS),
            help=f"Card length in bits. Default: {DEFAULT_FORMAT}",
        )
        parser.add_argument(
            "--fc",
            type=int,
            metavar="<dec>",
            help="Facility code, 0-255, or 0-16383 for 36 bits",
        )
        parser.add_argument(
            "--cn",
            type=int,
            metavar="<dec>",
            help="Card number of 16, 20 or 30 bits, for a card of 26, 36 or 40 bits",
        )
        parser.add_argument(
            "--raw",
            metavar="<hex>",
            help="The whole 12-byte frame, instead of the other card options. Only this copies a card exactly",
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        required = (args.xor, args.fc, args.cn)
        given = [value for value in (*required, args.fmt) if value is not None]
        if args.raw is not None:
            if given:
                raise ArgsParserError("Give either --raw, or --xor, --fc and --cn")
            return from_raw(args.raw)
        if not given:
            return None
        if None in required:
            raise ArgsParserError("Give --xor, --fc and --cn together")
        length = DEFAULT_FORMAT if args.fmt is None else args.fmt
        return pack(args.xor, length, args.fc, args.cn)

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        length, fc, cn = unpack(card_data)
        fields = [
            ("Format", f"{length} bits"),
            ("FC", str(fc)),
            ("Card", str(cn)),
            ("XOR key", str(card_data[0])),
        ]
        if card_data != pack(card_data[0], length, fc, cn):
            # The other options can't set these, or the bits after the card number
            profile = int.from_bytes(card_data[2:4], "big")
            fields += [
                ("Check bits", f"{card_data[1] & 3} (needs --raw)"),
                ("Profile", f"0x{profile:04X} (needs --raw)"),
            ]
        return [*fields, ("Raw", to_frame(card_data).hex().upper())]


PROTOCOL = GProxII()
