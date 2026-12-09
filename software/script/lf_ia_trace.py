"""Decoder for the interactive LF engine's exchange log (the `lf interactive trace` stream).

The firmware keeps the trace as a byte stream of variable-length entries in a flash area of its own
(``firmware/application/src/rfid/nfctag/lf/interactive/lf_ia_trace.c``, format ``LF_IA_LOG_FORMAT``).
The host reads the summary with ``LF_IA_LOG_INFO`` (3192) and the stream with ``LF_IA_LOG_READ`` (3193,
offset-based), and clears it with ``LF_IA_LOG_CLEAR`` (3194). This module turns the stream bytes into
entries; the CLI renders them.

Kept apart from the transport so it can be unit-tested against a stream the firmware's own host test
produced (``tests/test_lf_ia_trace.py``).
"""

import struct

LOG_FORMAT = 1
ENTRY_MAGIC = 0xA0 + LOG_FORMAT

# Entry types (lf_ia_trace.c).
E_HEADER, E_FIELD_OFF, E_COMMAND, E_TOTALS, E_FIRMWARE = 1, 2, 3, 4, 5

# Command-entry flags (CF_).
CF_LATE = 1 << 0
CF_GAPS_DROPPED = 1 << 1
CF_ENCODE_FAILED = 1 << 2
CF_MEASURED = 1 << 3
CF_GAPS = 1 << 4
CF_TX = 1 << 5

# Field-off record flags that the engine keeps (LF_IA_TRF_).
TRF_FIELD_BACK = 1 << 3

# Session outcome (OUTCOME_), as the firmware records it in a field-off entry.
OUTCOME_NONE, OUTCOME_FAILURE, OUTCOME_SUCCESS = 0, 1, 2

LOG_STATES = {1: "erasing", 2: "ready", 3: "full", 4: "broken"}
LOGI_RECOVERED = 1 << 0
LOGI_FILLING = 1 << 1

# lf_ia_trace_info_t, then lf_ia_stats_t, both packed, little-endian.
INFO = struct.Struct("<BBBBHHIIIIIIIHH")
INFO_FIELDS = (
    "format", "state", "flags", "reserved", "erase_left", "boot", "session", "capacity",
    "saved", "pending", "ram_size", "dropped", "not_kept", "slot_done", "recover_bad",
)
STATS = struct.Struct("<7I")
STATS_FIELDS = ("sessions", "commands", "responses", "late", "buffers", "buffer_slips", "max_handler_us")

# The fixed head of an E_COMMAND payload (the decoded and sent bits, then the gaps, follow it).
CMD_FIXED = struct.Struct("<HBBIHHHhHHBBHHHHHH")
CMD_FIELDS = (
    "session", "flags", "vd", "t_us", "detect", "ready", "due", "tx_err", "tx_len", "seen",
    "n_gaps", "n_bits", "n_tx_bits", "split", "level", "n_noise", "max_gap_us", "n_runs",
)


def crc16(data: bytes) -> int:
    """CRC-16/CCITT (poly 0x1021, init 0xFFFF, not reflected): the firmware's trailer checksum."""
    c = 0xFFFF
    for x in data:
        c ^= x << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c


def bitstr(data: bytes, n: int) -> str:
    """The first ``n`` bits of ``data``, most-significant bit first, as the firmware packs them."""
    return "".join("1" if data[i // 8] >> (7 - i % 8) & 1 else "0" for i in range(min(n, 8 * len(data))))


def parse_info(payload: bytes) -> dict:
    """An ``LF_IA_LOG_INFO`` reply: the summary fields and the stats that go with them."""
    info = dict(zip(INFO_FIELDS, INFO.unpack_from(payload)))
    info["stats"] = dict(zip(STATS_FIELDS, STATS.unpack_from(payload, INFO.size)))
    return info


def decode_entry(entry_type: int, payload: bytes) -> dict:
    """One entry's payload (the bytes between its header and trailer words) as a dict."""
    if entry_type == E_HEADER:
        boot, session, t_on, slot, mode = struct.unpack_from("<HHIBB", payload)
        return {
            "type": "header", "boot": boot, "session": session,
            "t_on_us": t_on, "slot": slot, "mode": mode,
        }
    if entry_type == E_COMMAND:
        c = dict(zip(CMD_FIELDS, CMD_FIXED.unpack_from(payload)))
        c["type"] = "command"
        vd = c.pop("vd")
        c["verdict"], c["decode"] = vd & 0xF, vd >> 4
        pos = CMD_FIXED.size
        nb = (min(c["n_bits"], 128) + 7) // 8
        nt = (min(c["n_tx_bits"], 128) + 7) // 8
        c["bits"] = bitstr(payload[pos:pos + nb], c["n_bits"])
        c["tx_bits"] = bitstr(payload[pos + nb:pos + nb + nt], c["n_tx_bits"])
        pos += nb + nt
        c["gaps"] = None
        if c["flags"] & CF_GAPS:
            ng = min(c["n_gaps"], 48)
            g = struct.unpack_from("<%dH" % (2 * ng), payload, pos)
            c["gaps"] = [(g[2 * k], g[2 * k + 1]) for k in range(ng)]
        return c
    if entry_type == E_FIELD_OFF:
        session, flags, status, t_us, level, snr, fc, meas, outcome, n = struct.unpack_from("<HBBIHhIBBH", payload)
        return {
            "type": "field_off", "session": session, "flags": flags, "meas_status": status,
            "t_us": t_us, "level": level, "snr_db10": snr, "fc_measured_dhz": fc,
            "meas_us": meas * 32, "outcome": outcome, "commands": n,
        }
    if entry_type == E_FIRMWARE:
        return {"type": "firmware", "version": payload.split(b"\0")[0].decode(errors="replace")}
    if entry_type == E_TOTALS:
        boot, done, session, dropped, not_kept, _ = struct.unpack_from("<HHIIII", payload)
        return {
            "type": "totals", "boot": boot, "slot_done": done, "session": session,
            "dropped": dropped, "not_kept": not_kept,
            "stats": dict(zip(STATS_FIELDS, STATS.unpack_from(payload, 20))),
        }
    return {"type": "unknown", "entry_type": entry_type}


def parse_stream(data: bytes):
    """The entries in order, and the stream offsets where a run of words failed the header/checksum.

    An entry is whole words: a header word (ENTRY_MAGIC, type, length in words, 0), the payload padded
    with zeros, and a trailer word (CRC-16/CCITT of all before it, the length again, 0). A word that
    does not parse is skipped; a run of them is reported once, at its first offset, as the firmware's
    own reference parser does.
    """
    entries, bad, pos, in_bad = [], [], 0, False
    while pos < len(data):
        n = 4 * data[pos + 2] if pos + 8 <= len(data) else 0
        ok = (
            n
            and data[pos] == ENTRY_MAGIC
            and data[pos + 2] >= 2
            and pos + n <= len(data)
            and data[pos + n - 2] == data[pos + 2]
            and struct.unpack_from("<H", data, pos + n - 4)[0] == crc16(data[pos:pos + n - 4])
        )
        if not ok:
            if not in_bad:
                bad.append(pos)
            in_bad = True
            pos += 4
            continue
        in_bad = False
        entries.append(decode_entry(data[pos + 1], data[pos + 4:pos + n - 4]))
        pos += n
    return entries, bad
