"""ICT card data: the whole 28-byte frame. The fields of its Manchester-coded data aren't known."""

from typing import NamedTuple

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol, parse_hex

DATA_BYTES = 28


class IctCard(NamedTuple):
    form: str
    bit_count: int
    digits: str


def _pairs(bits: str) -> str:
    decoded = {"01": "0", "10": "1"}
    try:
        return "".join(decoded[bits[i : i + 2]] for i in range(0, len(bits), 2))
    except KeyError:
        raise ValueError("The ICT frame has a Manchester error") from None


def unpack(data: bytes) -> IctCard:
    if len(data) != DATA_BYTES:
        raise ValueError(f"An ICT frame must be exactly {DATA_BYTES} bytes")
    bits = f"{int.from_bytes(data, 'big'):0{DATA_BYTES * 8}b}"
    if data[0] == 0xF6:
        form, end = "24X", 192
    elif bits.startswith(f"{0xF5565:020b}"):
        form, end = "GT 081", 156
    else:
        raise ValueError("An ICT frame starts with F6 or F5565")
    if "1" in bits[end:]:
        raise ValueError(f"The last {len(bits) - end} bits of this ICT frame must be 0")
    decoded = _pairs(bits[4:end])
    if form == "GT 081":
        # Proxmark3 prints two more zero bits for this form
        decoded += "00"
    return IctCard(form, len(decoded), f"{int(decoded, 2):0{(len(decoded) + 3) // 4}x}")


class Ict(LFProtocol):
    tag_type = TagSpecificType.ICT
    name = "ict"
    title = "ICT"

    def add_card_args(self, parser):
        parser.add_argument(
            "--raw",
            metavar="<hex>",
            help="The whole 28-byte frame, as Proxmark3 prints it",
        )

    def card_from_args(self, args):
        if args.raw is None:
            return None
        try:
            card_data = parse_hex(args.raw, "--raw", DATA_BYTES)
            unpack(card_data)
        except ValueError as error:
            raise ArgsParserError(str(error)) from None
        return card_data

    def describe_card(self, card_data):
        card = unpack(card_data)
        return [
            ("Type", f"ICT {card.form}"),
            ("Decoded", f"{card.digits} ({card.bit_count} bits)"),
            ("Raw", card_data.hex().upper()),
        ]


PROTOCOL = Ict()
