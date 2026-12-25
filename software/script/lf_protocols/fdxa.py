"""FDX-A card data: the ID as Proxmark3's `lf destron` prints it, 5 bytes with 7 bits in each."""

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol, parse_hex

DATA_BYTES = 5


def check(data: bytes) -> bytes:
    if len(data) != DATA_BYTES:
        raise ValueError(f"An FDX-A ID must be exactly {DATA_BYTES} bytes")
    if any(byte & 0x80 for byte in data):
        raise ValueError(
            "Each byte of an FDX-A ID must be 00 to 7F, without the parity bit"
        )
    return data


class Fdxa(LFProtocol):
    tag_type = TagSpecificType.FDXA
    name = "fdxa"
    title = "FDX-A"

    def add_card_args(self, parser):
        parser.add_argument(
            "--id", metavar="<hex>", help="5-byte ID. Each byte is 00 to 7F"
        )

    def card_from_args(self, args):
        if args.id is None:
            return None
        try:
            return check(parse_hex(args.id, "--id", DATA_BYTES))
        except ValueError as error:
            raise ArgsParserError(str(error)) from None

    def describe_card(self, card_data):
        return [("ID", check(card_data).hex().upper())]


PROTOCOL = Fdxa()
