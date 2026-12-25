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
# Where an FSK bit ends, in bits 4 and 5 of the flags
FSK_EDGE_SHIFT, FSK_EDGE_MASK = 4, 0x30
FSK_CEIL, FSK_FIXED = 1, 2

# The record version, then three zeros
RECORD_HEADER = bytes([1, 0, 0, 0])
FRAME_MAX_BYTES = 28
# The entries in the firmware's waveform buffer (LF_WAVE_MAX_ENTRIES) and the PWM's shortest period
WAVE_MAX_ENTRIES = 1408
COUNTER_TOP_MIN = 3
# The PWM's ticks in a carrier cycle with CARRIER_134, and the most ticks that an entry holds
TICKS_PER_CYCLE_134 = 119
COUNTER_TOP_MAX = 0x7FFE

# T5577 block 0
RATES = (8, 16, 32, 40, 50, 64, 100, 128)
ASK_MODES = {
    0x00000: (NRZ, INVERT),
    0x08000: (MANCHESTER, 0),
    0x10000: (BIPHASE, TWICE),
    0x18000: (BIPHASE, INVERT | TWICE),
}
FSK_MODES = {0x4000: (5, 8), 0x5000: (10, 8), 0x6000: (8, 5), 0x7000: (8, 10)}
PSK_MODES = {0x1000: (1, 0), 0x2000: (2, TWICE), 0x3000: (3, TWICE)}
PSK_SUBCARRIERS = {0x000: 2, 0x400: 4, 0x800: 8}
X_MODE = 0x20000
# In extended mode this bit is the sequence start marker
SEQUENCE_TERMINATOR = 0x08
X_INVERSE_DATA = 0x02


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
            # A T55x7's direct mode has the flag set. Its biphase with the flag is called diphase.
            if self.coding == BIPHASE and self.flags & INVERT:
                name = "ASK diphase"
            elif self.coding != BIPHASE and (self.coding == NRZ) != bool(
                self.flags & INVERT
            ):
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


def describe_differences(flags: int) -> list[str]:
    """How a card type's signal differs from the raw record's, from an answer to LF_RAW_IDENTIFY"""
    texts = {
        TERMINATOR: "only one of the raw card and this type has a sequence terminator",
        INVERT: "this type swaps the raw card's two signal levels",
        CARRIER_134: "only one of the raw card and this type plays at 134.2 kHz",
    }
    known = [text for flag, text in texts.items() if flags & flag]
    unknown = flags & ~sum(texts)
    if unknown:
        known.append(f"this client doesn't know the difference 0x{unknown:02X}")
    return known


def is_extended(block0: int) -> bool:
    """Whether block 0 turns on extended mode, which also needs a master key of 6 or 9"""
    return bool(block0 & X_MODE) and block0 >> 28 in (6, 9)


def modulation_from_t55xx(block0: int) -> Union[Modulation, None]:
    """The twin of the firmware's lf_modulation_from_t55xx(). None if the modulators can't describe block 0."""
    # With maxblock 0 the card sends block 0 itself
    frame_bits = (((block0 >> 5) & 0x07) or 1) * 32
    flags = 0
    inverse = False
    if is_extended(block0):
        rate = 2 * ((block0 >> 18) & 0x3F) + 2
        inverse = bool(block0 & X_INVERSE_DATA)
        if block0 & SEQUENCE_TERMINATOR:
            frame_bits = 2 * (frame_bits + 2)
            if frame_bits > FRAME_MAX_BYTES * 8:
                return None
    else:
        rate = RATES[(block0 >> 18) & 0x07]
        if block0 & SEQUENCE_TERMINATOR:
            flags = TERMINATOR
    mode = block0 & 0x1F000
    if mode in ASK_MODES:
        coding, mode_flags = ASK_MODES[mode]
        if inverse:
            if coding != BIPHASE:
                return None
            mode_flags ^= INVERT
        return Modulation(ASK, coding, rate, 0, 0, flags | mode_flags, frame_bits)
    if mode in FSK_MODES:
        div_0, div_1 = FSK_MODES[mode][:: -1 if inverse else 1]
        return Modulation(FSK, 0, rate, div_0, div_1, flags, frame_bits)
    if mode in PSK_MODES:
        if inverse and mode != 0x1000:
            return None
        subcarrier = PSK_SUBCARRIERS.get(block0 & 0xC00)
        if subcarrier is None:
            return None
        coding, mode_flags = PSK_MODES[mode]
        return Modulation(
            PSK, coding, rate, subcarrier, 0, flags | mode_flags, frame_bits
        )
    return None


def fsk_entries(mod: Modulation, frame: bytes) -> int:
    """The waveform entries that an FSK frame takes, one per subcarrier period. 0 if a bit is too short for one."""
    divs = (mod.sub_div_0, mod.sub_div_1)[:: -1 if mod.flags & INVERT else 1]
    edge = (mod.flags & FSK_EDGE_MASK) >> FSK_EDGE_SHIFT
    ticks = TICKS_PER_CYCLE_134 if mod.flags & CARRIER_134 else 1
    entries = 0
    if mod.flags & TERMINATOR:
        periods = (mod.bit_cycles + divs[1] // 2) // divs[1]
        # An undamped entry follows the tone and fills two bit periods
        undamped = (2 * mod.bit_cycles - periods * divs[1]) * ticks
        if (
            periods == 0
            or not COUNTER_TOP_MIN <= undamped <= COUNTER_TOP_MAX
            or divs[1] * ticks < COUNTER_TOP_MIN
        ):
            return 0
        entries = 2 * (periods + 1)
    cycles = 0
    for i in range(mod.frame_bits * (2 if mod.flags & TWICE else 1)):
        k = i % mod.frame_bits
        div = divs[frame[k // 8] >> (7 - k % 8) & 1]
        left = (i + 1) * mod.bit_cycles - cycles
        if edge == FSK_FIXED:
            periods = (mod.bit_cycles + div // 2) // div
        elif edge == FSK_CEIL:
            periods = -(-left // div)
        else:
            periods = -((div - 2 * left) // (2 * div))
        if periods <= 0 or div * ticks < COUNTER_TOP_MIN:
            return 0
        cycles += periods * div
        entries += periods
    return entries


def has_known_values(mod: Modulation) -> bool:
    """The twin of only_known_values() in the firmware's lf_raw.c, with the ranges that the modulators check"""
    flags = INVERT | TWICE | CARRIER_134
    if mod.modulation == ASK:
        flags |= TERMINATOR
        known = mod.coding <= BIPHASE and mod.sub_div_0 == mod.sub_div_1 == 0
    elif mod.modulation == FSK:
        flags |= TERMINATOR | FSK_EDGE_MASK
        known = (
            mod.coding == 0
            and 0 not in (mod.sub_div_0, mod.sub_div_1)
            and mod.flags & FSK_EDGE_MASK != FSK_EDGE_MASK
        )
    elif mod.modulation == PSK:
        known = 1 <= mod.coding <= 3 and mod.sub_div_0 != 0 and mod.sub_div_1 == 0
    else:
        return False
    return (
        known
        and not mod.flags & ~flags
        and mod.bit_cycles != 0
        and 1 <= mod.frame_bits <= FRAME_MAX_BYTES * 8
    )


def refusal(mod: Modulation, frame: bytes) -> Union[str, None]:
    """Why the firmware's modulators can't play this frame, or None if they can"""
    if mod.flags & TERMINATOR and (
        mod.modulation == PSK or (mod.modulation == ASK and mod.coding == BIPHASE)
    ):
        return "The Chameleon can't play the sequence terminator (block 0 bit 0x00000008) with biphase or PSK"
    if not has_known_values(mod):
        return "The Chameleon doesn't know this air format"
    if mod.flags & TERMINATOR and (
        mod.flags & TWICE
        or (mod.modulation == ASK and (mod.coding == NRZ) != bool(mod.flags & INVERT))
    ):
        return "The Chameleon can't play the sequence terminator with this air format's flags"
    if mod.modulation == PSK and mod.bit_cycles % mod.sub_div_0:
        return f"PSK needs a bit rate that is a multiple of its subcarrier, and RF/{mod.bit_cycles} isn't one of fc/{mod.sub_div_0}"
    if mod.modulation == ASK:
        shortest = mod.bit_cycles // 2 if mod.coding == BIPHASE else mod.bit_cycles
        if mod.flags & CARRIER_134:
            shortest *= TICKS_PER_CYCLE_134
        if shortest < COUNTER_TOP_MIN:
            return f"RF/{mod.bit_cycles} is too fast for the Chameleon with this modulation"
        if mod.coding != NRZ and mod.bit_cycles % 2:
            return (
                f"RF/{mod.bit_cycles} has no middle of the bit in whole carrier cycles"
            )
    if mod.modulation == FSK:
        entries = fsk_entries(mod, frame)
        if entries == 0:
            return f"RF/{mod.bit_cycles} is too fast for fc/{mod.sub_div_0} and fc/{mod.sub_div_1}"
        if entries > WAVE_MAX_ENTRIES:
            return (
                f"This FSK frame is too long for the Chameleon: {mod.frame_bits} bits at RF/{mod.bit_cycles} take "
                f"{entries} subcarrier periods, and its waveform buffer holds {WAVE_MAX_ENTRIES}"
            )
    return None


def t55xx_frame(blocks: list[int]) -> tuple[Union[Modulation, None], bytes]:
    """The air format and the frame that a T55x7 with these page 0 blocks sends over and over"""
    block0 = blocks[0]
    data_blocks = blocks[1 : 1 + ((block0 >> 5) & 0x07)] or [block0]
    # Extended mode's inverse data inverts the bits before the modulator. modulation_from_t55xx() covers it for the other
    # modes.
    if (
        is_extended(block0)
        and block0 & X_INVERSE_DATA
        and block0 & 0x1F000 in (0x0, 0x8000, 0x2000, 0x3000)
    ):
        data_blocks = [block ^ 0xFFFFFFFF for block in data_blocks]
        block0 &= ~X_INVERSE_DATA
    mod = modulation_from_t55xx(block0)
    bits = "".join(f"{block:032b}" for block in data_blocks)
    if is_extended(block0) and block0 & SEQUENCE_TERMINATOR:
        bits = "10" + bits + "01" + bits
    bits = bits.ljust((len(bits) + 7) // 8 * 8, "0")
    return mod, int(bits, 2).to_bytes(len(bits) // 8, "big")


def record_from_t55xx(blocks: list[int]) -> bytes:
    """Slot data that plays what a T55x7 with these page 0 blocks sends"""
    block0 = blocks[0]
    max_block = (block0 >> 5) & 0x07
    if len(blocks) <= max_block:
        raise ArgsParserError(
            f"Block 0 {block0:08X} sends {max_block} data blocks, and only {len(blocks) - 1} were given"
        )
    if is_extended(block0) and block0 & SEQUENCE_TERMINATOR and max_block > 3:
        raise ArgsParserError(
            "The Chameleon plays the sequence start marker (block 0 bit 0x00000008 in extended mode) with up to 3 data "
            f"blocks, and block 0 {block0:08X} sends {max_block}"
        )
    mod, frame = t55xx_frame(blocks)
    if mod is None:
        raise ArgsParserError(
            f"Block 0 {block0:08X} has a modulation or a PSK subcarrier that the T55x7 datasheet doesn't define"
        )
    reason = refusal(mod, frame)
    if reason is not None:
        raise ArgsParserError(reason)
    return RECORD_HEADER + mod.pack() + frame.ljust(FRAME_MAX_BYTES, b"\x00")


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
        if len(card_data) != 12 + FRAME_MAX_BYTES or card_data[:4] != RECORD_HEADER:
            raise ValueError("This isn't a raw LF record")
        mod = Modulation(*struct.unpack("<6BH", card_data[4:12]))
        reason = refusal(mod, card_data[12:])
        if reason is not None:
            raise ValueError(reason)
        if int.from_bytes(card_data[12:], "big") % (
            1 << (FRAME_MAX_BYTES * 8 - mod.frame_bits)
        ):
            raise ValueError("The raw LF record has bits past the end of its frame")
        frame = card_data[12 : 12 + (mod.frame_bits + 7) // 8]
        return [("Format", str(mod)), ("Frame", frame.hex().upper())]


PROTOCOL = RawLF()
