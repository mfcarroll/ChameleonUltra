"""NexWatch cards, also sold as Nexkey, Quadrakey and Honeywell"""

import argparse
from typing import Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol, parse_hex

CN_MAX = 0xFFFFFFFF
MODE_MAX = 15
DEFAULT_MODE = 1
DEFAULT_BRAND = "quadrakey"

# The byte that each brand puts into its checksum
BRANDS = {"nexkey": 0x88, "quadrakey": 0xBE, "honeywell": 0x86}

# The frame before the slot data: the preamble and 32 zero bits
FRAME_START = bytes([0x56, 0, 0, 0, 0])


def reverse_bits(value: int, count: int) -> int:
    return int(f"{value:0{count}b}"[::-1], 2)


def scramble(cn: int) -> int:
    """Reorder the card number's bits: bit 8k + n goes to bit 4n + k, for k 0 to 3 and n 0 to 7"""
    return sum((cn >> 8 * k + n & 1) << 4 * n + k for n in range(8) for k in range(4))


def descramble(scrambled: int) -> int:
    return sum(
        (scrambled >> 4 * n + k & 1) << 8 * k + n for n in range(8) for k in range(4)
    )


def parity(scrambled: int, mode: int) -> int:
    value = mode
    for shift in range(0, 32, 4):
        value ^= scrambled >> shift & 0xF
    # The first and last bits are swapped
    return value & 0b0110 | value >> 3 | (value & 1) << 3


def checksum(cn: int, parity_bits: int, brand_byte: int) -> int:
    top, *rest = cn.to_bytes(4, "big")
    total = top - sum(rest) - brand_byte - reverse_bits(parity_bits, 4)
    return reverse_bits(total & 0xFF, 8)


def pack(cn: int, mode: int, brand_byte: int) -> bytes:
    """Return the slot data of a card"""
    if not 0 <= cn <= CN_MAX:
        raise ArgsParserError(f"CN must be 0-{CN_MAX}")
    if not 0 <= mode <= MODE_MAX:
        raise ArgsParserError(f"The mode must be 0-{MODE_MAX}")
    scrambled = scramble(cn)
    parity_bits = parity(scrambled, mode)
    return scrambled.to_bytes(4, "big") + bytes(
        [mode << 4 | parity_bits, checksum(cn, parity_bits, brand_byte), 0]
    )


def unpack(card_data: bytes) -> tuple[int, int, int]:
    """Return the card number, the mode and the brand byte that fits the checksum"""
    cn = descramble(int.from_bytes(card_data[:4], "big"))
    brand_byte = -reverse_bits(card_data[5], 8) - reverse_bits(card_data[4] & 0xF, 4)
    top, *rest = cn.to_bytes(4, "big")
    return cn, card_data[4] >> 4, (brand_byte + top - sum(rest)) & 0xFF


def parity_ok(card_data: bytes) -> bool:
    scrambled = int.from_bytes(card_data[:4], "big")
    return parity(scrambled, card_data[4] >> 4) == card_data[4] & 0xF


def from_raw(raw: str) -> bytes:
    """Return the slot data of a frame in hex, as Proxmark prints it"""
    frame = parse_hex(raw, "--raw", 12)
    if not frame.startswith(FRAME_START):
        raise ArgsParserError("A NexWatch frame starts with 5600000000")
    card_data = frame[len(FRAME_START) :]
    if not parity_ok(card_data):
        raise ArgsParserError("The parity in --raw is wrong")
    return card_data


class NexWatch(LFProtocol):
    tag_type = TagSpecificType.NexWatch
    name = "nexwatch"
    title = "NexWatch"

    def add_card_args(self, parser: argparse.ArgumentParser):
        parser.add_argument(
            "--cn", type=int, metavar="<dec>", help=f"Card number, 0-{CN_MAX}"
        )
        parser.add_argument(
            "-m",
            "--mode",
            type=int,
            metavar="<dec>",
            help=f"Mode, 0-{MODE_MAX}. Default: {DEFAULT_MODE}",
        )
        parser.add_argument(
            "--brand",
            choices=list(BRANDS),
            help=f"Brand, which changes the checksum. Default: {DEFAULT_BRAND}",
        )
        parser.add_argument(
            "--raw",
            metavar="<hex>",
            help="The whole 12-byte frame, instead of the other card options",
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        others = (args.mode, args.brand)
        if args.raw is not None:
            if args.cn is not None or others != (None, None):
                raise ArgsParserError("Give either --raw, or --cn, --mode and --brand")
            return from_raw(args.raw)
        if args.cn is None:
            if others != (None, None):
                raise ArgsParserError("Give the card number with --cn")
            return None
        mode = DEFAULT_MODE if args.mode is None else args.mode
        return pack(args.cn, mode, BRANDS[args.brand or DEFAULT_BRAND])

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        if len(card_data) != 7 or not parity_ok(card_data):
            raise ValueError("The parity is wrong")
        cn, mode, brand_byte = unpack(card_data)
        brands = [
            name.capitalize() for name, value in BRANDS.items() if value == brand_byte
        ]
        brand = brands[0] if brands else f"Unknown (0x{brand_byte:02X})"
        return [
            ("Card", str(cn)),
            ("Mode", str(mode)),
            ("Brand", brand),
            ("Raw", (FRAME_START + card_data).hex().upper()),
        ]


PROTOCOL = NexWatch()
