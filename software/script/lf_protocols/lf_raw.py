"""The general raw type: a slot that stores an air format and a frame, imported from a T55x7's blocks."""

import argparse
import json
import re
import struct
from pathlib import Path
from typing import NamedTuple, Union

from chameleon_enum import TagSpecificType
from chameleon_utils import ArgsParserError
from lf_protocols import LFProtocol

# These values match lf_modulation.h
ASK, FSK, PSK = 1, 2, 3
NRZ, MANCHESTER, BIPHASE = 0, 1, 2
INVERT, TWICE, TERMINATOR, CARRIER_134 = 0x01, 0x02, 0x04, 0x08

RECORD_VERSION = 1
FRAME_MAX_BYTES = 28

# T5577 block 0
RATES = (8, 16, 32, 40, 50, 64, 100, 128)
ASK_MODES = {
    0x00000: (NRZ, 0),
    0x08000: (MANCHESTER, 0),
    0x10000: (BIPHASE, TWICE),
    0x18000: (BIPHASE, INVERT | TWICE),
}
FSK_MODES = {0x4000: (5, 8), 0x5000: (10, 8), 0x6000: (8, 5), 0x7000: (8, 10)}
PSK_MODES = {0x1000: (1, 0), 0x2000: (2, TWICE), 0x3000: (3, TWICE)}
PSK_SUBCARRIERS = {0x000: 2, 0x400: 4, 0x800: 8}
X_MODE = 0x20000
SEQUENCE_TERMINATOR = 0x08


class Modulation(NamedTuple):
    """The fields of the firmware's lf_modulation_t"""

    modulation: int
    coding: int
    bit_cycles: int
    sub_div_0: int
    sub_div_1: int
    flags: int
    frame_bits: int

    def pack(self) -> bytes:
        return struct.pack("<6BH", *self)

    def __str__(self) -> str:
        if self.modulation == ASK:
            name = {
                NRZ: "ASK direct",
                MANCHESTER: "ASK Manchester",
                BIPHASE: "ASK biphase",
            }.get(self.coding, "ASK?")
            if self.flags & INVERT:
                name += " inverted"
        elif self.modulation == FSK:
            name = f"FSK fc/{self.sub_div_0} for a 0, fc/{self.sub_div_1} for a 1"
        elif self.modulation == PSK:
            name = f"PSK{self.coding} fc/{self.sub_div_0}"
        else:
            name = f"unknown ({self.modulation})"
        if self.flags & TERMINATOR:
            name += " with terminator"
        if self.flags & CARRIER_134:
            name += " at 134.2 kHz"
        return f"{name}, RF/{self.bit_cycles}, {self.frame_bits} bits"


def modulation_from_t55xx(block0: int) -> Union[Modulation, None]:
    """The twin of the firmware's lf_modulation_from_t55xx(). None if the modulators can't describe block 0."""
    frame_bits = ((block0 >> 5) & 0x07) * 32
    if frame_bits == 0 or block0 & X_MODE:
        return None
    rate = RATES[(block0 >> 18) & 0x07]
    flags = TERMINATOR if block0 & SEQUENCE_TERMINATOR else 0
    mode = block0 & 0x1F000
    if mode in ASK_MODES:
        coding, mode_flags = ASK_MODES[mode]
        return Modulation(ASK, coding, rate, 0, 0, flags | mode_flags, frame_bits)
    if mode in FSK_MODES:
        return Modulation(FSK, 0, rate, *FSK_MODES[mode], flags, frame_bits)
    if mode in PSK_MODES:
        subcarrier = PSK_SUBCARRIERS.get(block0 & 0xC00)
        if subcarrier is None:
            return None
        coding, mode_flags = PSK_MODES[mode]
        return Modulation(
            PSK, coding, rate, subcarrier, 0, flags | mode_flags, frame_bits
        )
    return None


def record_from_t55xx(blocks: list[int]) -> bytes:
    """Slot data that plays what a T55x7 with these page 0 blocks sends"""
    mod = modulation_from_t55xx(blocks[0])
    if mod is None:
        raise ArgsParserError(
            f"Block 0 {blocks[0]:08X} asks for something the Chameleon can't play"
        )
    if mod.flags & TERMINATOR and (mod.modulation, mod.coding) != (ASK, MANCHESTER):
        raise ArgsParserError(
            "The Chameleon plays the sequence terminator (block 0 bit 0x00000008) only with Manchester"
        )
    data_blocks = blocks[1 : 1 + mod.frame_bits // 32]
    if len(data_blocks) * 32 != mod.frame_bits:
        raise ArgsParserError(
            f"Block 0 {blocks[0]:08X} sends {mod.frame_bits // 32} data blocks, and only {len(data_blocks)} were given"
        )
    frame = b"".join(block.to_bytes(4, "big") for block in data_blocks)
    header = bytes([RECORD_VERSION, 0, 0, 0]) + mod.pack()
    return header + frame.ljust(FRAME_MAX_BYTES, b"\x00")


def blocks_from_dump(path: Path) -> list[int]:
    """Page 0 of a T55x7 dump from Proxmark3, .bin or .json"""
    try:
        if path.suffix.lower() == ".json":
            blocks = json.loads(path.read_text())["blocks"]
            words = [blocks[str(i)] for i in range(8)]
            if not all(re.fullmatch(r"[0-9a-fA-F]{8}", word) for word in words):
                raise ValueError("a block isn't 8 hex digits")
            return [int(word, 16) for word in words]
        data = path.read_bytes()
        if len(data) not in (32, 48):
            raise ArgsParserError(
                f"{path} has {len(data)} bytes. A T55x7 dump has 48, or 32 without page 1"
            )
        return list(struct.unpack(">8I", data[:32]))
    except OSError as error:
        raise ArgsParserError(f"Can't read {path}: {error.strerror}") from error
    except (KeyError, TypeError, ValueError) as error:
        raise ArgsParserError(f"{path} isn't a Proxmark3 T55x7 dump") from error


class RawLF(LFProtocol):
    tag_type = TagSpecificType.LF_RAW
    name = "raw"
    title = "Raw LF"

    def add_card_args(self, parser: argparse.ArgumentParser):
        group = parser.add_mutually_exclusive_group()
        group.add_argument(
            "--blocks",
            metavar="<hex,hex...>",
            help="T55x7 block 0 and its data blocks, 8 hex digits each",
        )
        group.add_argument(
            "--dump",
            metavar="<file>",
            help="T55x7 dump from Proxmark3 (.bin or .json)",
        )

    def card_from_args(self, args: argparse.Namespace) -> Union[bytes, None]:
        if args.dump is not None:
            return record_from_t55xx(blocks_from_dump(Path(args.dump)))
        if args.blocks is None:
            return None
        words = args.blocks.split(",")
        if not all(re.fullmatch(r"[0-9a-fA-F]{8}", word) for word in words):
            raise ArgsParserError("Each block must be 8 hex digits")
        return record_from_t55xx([int(word, 16) for word in words])

    def describe_card(self, card_data: bytes) -> list[tuple[str, str]]:
        if len(card_data) != 12 + FRAME_MAX_BYTES or card_data[0] != RECORD_VERSION:
            return [("Data", card_data.hex().upper())]
        mod = Modulation(*struct.unpack("<6BH", card_data[4:12]))
        frame = card_data[12 : 12 + (mod.frame_bits + 7) // 8]
        return [("Format", str(mod)), ("Frame", frame.hex().upper())]


PROTOCOL = RawLF()
