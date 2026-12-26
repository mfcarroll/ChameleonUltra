#!/usr/bin/env python3
"""
Host tests for the generic LF commands in app_cmd.c.

app_cmd.c doesn't compile on the host, so the test takes the handlers' text from it and gives them a fake slot.
"""

import unittest

from lf_host import SOURCE_ROOT, compile_and_run

PRELUDE = r"""
#include <assert.h>
#include <stdlib.h>
#include <string.h>

#include "lf_carrier_look.h"
#include "lf_emu_options.h"
#include "lf_emu_trim.h"
#include "protocols/protocols.h"

#define STATUS_PAR_ERR 0x60
#define STATUS_DEVICE_MODE_ERROR 0x66
#define STATUS_NOT_IMPLEMENTED 0x69
#define STATUS_SUCCESS 0x68
#define TAG_MAX_SLOT_NUM 8
#define PACKED __attribute__((packed))
#define U16HTONS(x) ((uint16_t)(((x) & 0xFFu) << 8 | ((x) >> 8 & 0xFFu)))
#define U16NTOHS(x) U16HTONS(x)
#define U32HTONL(x) __builtin_bswap32(x)

typedef struct {
    uint16_t length;
    uint8_t *buffer;
} tag_data_buffer_t;

typedef struct {
    uint16_t status;
    uint16_t length;
    uint8_t data[128];
} data_frame_tx_t;

static data_frame_tx_t frame;
static data_frame_tx_t *data_frame_make(uint16_t cmd, uint16_t status, uint16_t length, uint8_t *data) {
    (void)cmd;
    assert(length <= sizeof(frame.data));
    frame.status = status;
    frame.length = length;
    if (length > 0) {
        memcpy(frame.data, data, length);
    }
    return &frame;
}

// Card types with 4 bytes of data, and with 8 bytes more than the slot buffer below
static bool acme_encode(const uint8_t *data, uint8_t *out) {
    memcpy(out, data, 4);
    return data[0] != 0xEE;
}
#define SLOT_SIZE 20
#define MOD {.modulation = LF_MODULATION_ASK, .coding = LF_ASK_MANCHESTER, .bit_cycles = 32, .frame_bits = 32}
extern const protocol lf_raw;
static protocol small = {.tag_type = TAG_TYPE_EM410X_16, .data_size = 4, .mod = MOD, .encode = acme_encode};
static const protocol large = {
    .tag_type = TAG_TYPE_EM410X_32, .data_size = SLOT_SIZE + 8, .mod = MOD, .encode = acme_encode,
};
const protocol *lf_protocol_find(tag_specific_type_t type) {
    return type == small.tag_type ? &small : type == large.tag_type ? &large : type == TAG_TYPE_LF_RAW ? &lf_raw : NULL;
}
// More types than the answer has room for. Each one is a card of any 32 bits.
static uint8_t type_count;
static uint8_t any_coding = LF_ASK_MANCHESTER;
static uint8_t any_flags;
static bool any_decode(const uint8_t *in, uint8_t *data) {
    memcpy(data, in, 4);
    return true;
}
const protocol *lf_protocol_at(uint8_t index) {
    static protocol any = {.tag_type = 0x1234, .data_size = 4, .mod = MOD, .encode = acme_encode, .decode = any_decode};
    any.mod.coding = any_coding;
    any.mod.flags = any_flags;
    return index == 0 ? &lf_raw : index < type_count ? &any : NULL;
}

static uint8_t *slot_data;
static tag_data_buffer_t slot_buffer;
static tag_specific_type_t slot_type;
static int loads;
static uint8_t tag_emulation_get_slot(void) { return 0; }
static void tag_emulation_get_specific_types_by_slot(uint8_t slot, tag_slot_specific_type_t *types) {
    (void)slot;
    types->tag_lf = slot_type;
}
static tag_data_buffer_t *get_buffer_by_tag_type(tag_specific_type_t type) {
    (void)type;
    return &slot_buffer;
}
static bool tag_emulation_load_by_buffer(tag_specific_type_t type, bool update_crc) {
    (void)type;
    (void)update_crc;
    loads++;
    return true;
}

static lf_emu_slot_options_t options[TAG_MAX_SLOT_NUM];
lf_emu_slot_options_t lf_emu_options_get(uint8_t slot) { return options[slot]; }
bool lf_emu_options_set(uint8_t slot, lf_emu_slot_options_t value) {
    if (value.mode > LF_EMU_MODE_AUTO) {
        return false;
    }
    options[slot] = value;
    return true;
}
static uint8_t not_supported = LF_EMU_MODE_DRIVE;  // as on a Lite
bool lf_emu_mode_supported(uint8_t mode) { return mode <= LF_EMU_MODE_AUTO && mode != not_supported; }
static uint8_t turns = 5;  // bit 0: drives, bit 1: had stock, bit 2: had the drive
void lf_emu_trim_status(lf_emu_trim_status_t *s) {
    *s = (lf_emu_trim_status_t) {
        .mode = LF_EMU_MODE_TRIM, .trim_ppm10 = -1086, .fields = 0x102, .looks = 3, .refused = 4, .checks = 5, .differed = 6,
        .drives = turns & 1, .had_stock = turns & 2, .had_drive = turns & 4,
    };
}
static void lf_tag_data_reload(tag_specific_type_t type) { loads += type == slot_type; }
static uint8_t log_count;
static bool look_works;
uint8_t lf_carrier_log(lf_carrier_result_t looks[LF_CARRIER_LOG_N]) {
    for (uint8_t i = 0; i < log_count; i++) {
        looks[i] = (lf_carrier_result_t) {.ppm10 = -1086 - i, .ripple = 0x6A4, .snr_db = 40, .status = LF_CARRIER_OK};
    }
    return log_count;
}
static bool lf_tag_carrier_look(lf_carrier_result_t *r) {
    memset(r, 0, sizeof(*r));
    log_count += look_works;
    return look_works;
}
"""

TEST = r"""
// The handler under test's answer about the only matching type: how its signal differs from the record's
#define DIFFERENCES(record) (assert(run(IDENTIFY, record, 40) == STATUS_SUCCESS && frame.length == 8), frame.data[2])
// Runs a handler with the request in a heap block of its exact size, so that the sanitizer sees a read past it
typedef data_frame_tx_t *(*handler_t)(uint16_t cmd, uint16_t status, uint16_t length, uint8_t *data);
static uint16_t run(handler_t handler, const uint8_t *request, uint16_t length) {
    uint8_t *data = malloc(length ? length : 1);
    if (length > 0) {
        memcpy(data, request, length);
    }
    const uint16_t status = handler(0, 0, length, data)->status;
    free(data);
    return status;
}
#define RUN(handler, ...) run(handler, (const uint8_t[]) {__VA_ARGS__}, sizeof((const uint8_t[]) {__VA_ARGS__}))
#define SET cmd_processor_lf_protocol_set_emu_data
#define GET cmd_processor_lf_protocol_get_emu_data
#define OPTIONS cmd_processor_lf_emu_options
#define IDENTIFY cmd_processor_lf_raw_identify
#define EMU_STATUS cmd_processor_lf_emu_status

int main(void) {
    slot_data = calloc(1, SLOT_SIZE);
    slot_buffer = (tag_data_buffer_t) {SLOT_SIZE, slot_data};
    static const uint8_t card[] = {1, 2, 3, 4};
    static const uint8_t trim[] = {LF_EMU_MODE_TRIM, 1, 0xFF, 0x88};

    slot_type = small.tag_type;
    assert((RUN(SET, 0, 101, 1, 2, 3, 4) == STATUS_SUCCESS && loads == 1));
    assert((RUN(GET, 0, 101) == STATUS_SUCCESS));
    assert(frame.length == 4 && memcmp(frame.data, card, 4) == 0);

    // Wrong lengths, invalid data, an unknown type and another type than the slot's: the slot keeps its data
    assert((RUN(SET, 0, 101, 1, 2, 3) == STATUS_PAR_ERR));
    assert((RUN(SET, 0, 101, 1, 2, 3, 4, 5) == STATUS_PAR_ERR));
    assert((RUN(SET, 0, 101, 0xEE, 2, 3, 4) == STATUS_PAR_ERR));
    assert((RUN(SET, 0, 99, 1, 2, 3, 4) == STATUS_PAR_ERR));
    assert((RUN(SET, 0) == STATUS_PAR_ERR && run(SET, NULL, 0) == STATUS_PAR_ERR));
    assert((RUN(GET, 0) == STATUS_PAR_ERR && run(GET, NULL, 0) == STATUS_PAR_ERR));
    assert((RUN(GET, 0, 101, 0) == STATUS_PAR_ERR));
    assert((RUN(GET, 0, 102) == STATUS_PAR_ERR));
    assert(loads == 1 && slot_data[0] == 1);

    // A type larger than the slot buffer
    slot_type = large.tag_type;
    assert((RUN(GET, 0, 102) == STATUS_PAR_ERR));
    uint8_t request[2 + SLOT_SIZE + 8] = {0, 102};
    assert(run(SET, request, sizeof(request)) == STATUS_PAR_ERR && loads == 1);

    assert((RUN(OPTIONS, 7, LF_EMU_MODE_TRIM, 1, 0xFF, 0x88) == STATUS_SUCCESS));
    assert(options[7].mode == LF_EMU_MODE_TRIM && options[7].flags == 1 && options[7].learned_ppm == -120);
    assert((RUN(OPTIONS, 7) == STATUS_SUCCESS));
    assert(frame.length == 4 && memcmp(frame.data, trim, 4) == 0);
    assert((RUN(OPTIONS, 8) == STATUS_PAR_ERR));
    assert((RUN(OPTIONS, 7, 9, 0, 0, 0) == STATUS_PAR_ERR));
    assert((RUN(OPTIONS, 7, 1, 0, 0) == STATUS_PAR_ERR && run(OPTIONS, NULL, 0) == STATUS_PAR_ERR));

    uint8_t record[41] = {1, 0, 0, 0, LF_MODULATION_ASK, LF_ASK_MANCHESTER, 32, 0, 0, 0, 32, 0, 0xCA, 0xFE, 0x12, 0x34};
    type_count = 1;
    assert(run(IDENTIFY, record, 40) == STATUS_SUCCESS && frame.length == 0);
    type_count = 3;
    static const uint8_t twice[] = {
        0x12, 0x34, 0, 4, 0xCA, 0xFE, 0x12, 0x34, 0x12, 0x34, 0, 4, 0xCA, 0xFE, 0x12, 0x34,
    };
    assert(run(IDENTIFY, record, 40) == STATUS_SUCCESS);
    assert(frame.length == sizeof(twice) && memcmp(frame.data, twice, sizeof(twice)) == 0);
    type_count = 200;
    assert(run(IDENTIFY, record, 40) == STATUS_SUCCESS && frame.length == 128);
    type_count = 2;
    record[9] = LF_MODF_TERMINATOR;
    assert(DIFFERENCES(record) == LF_MODF_TERMINATOR);
    // The answer's card has the record's bits inverted, which makes up for the flag
    record[9] = LF_MODF_INVERT;
    assert(DIFFERENCES(record) == 0 && frame.data[4] == 0x35);
    // Direct modulation. A T5577 damps the antenna for a 1, and this type does the opposite, as PAC does
    record[5] = any_coding = LF_ASK_NRZ;
    assert(DIFFERENCES(record) == LF_MODF_INVERT && frame.data[4] == 0xCA);
    record[9] = LF_MODF_INVERT | LF_MODF_TERMINATOR;
    assert(DIFFERENCES(record) == (LF_MODF_INVERT | LF_MODF_TERMINATOR));
    record[9] = 0;
    assert(DIFFERENCES(record) == LF_MODF_INVERT && frame.data[4] == 0x35);
    // A type that does as the T5577 does
    any_flags = LF_MODF_INVERT;
    assert(DIFFERENCES(record) == 0 && frame.data[4] == 0x35);
    record[9] = LF_MODF_INVERT;
    assert(DIFFERENCES(record) == 0 && frame.data[4] == 0xCA);
    record[5] = any_coding = LF_ASK_MANCHESTER;
    record[9] = 0;
    // A flag that only the type has
    any_flags = 0x08;
    assert(DIFFERENCES(record) == 0x08);
    any_flags = 0;
    assert(DIFFERENCES(record) == 0);
    assert(run(IDENTIFY, record, 39) == STATUS_PAR_ERR && run(IDENTIFY, record, 41) == STATUS_PAR_ERR);
    assert(run(IDENTIFY, NULL, 0) == STATUS_PAR_ERR);
    record[10] = 0;  // bits past the frame's end
    assert(run(IDENTIFY, record, 40) == STATUS_PAR_ERR);
    record[10] = 225;
    assert(run(IDENTIFY, record, 40) == STATUS_SUCCESS && frame.length == 0);
    record[0] = 2;
    assert(run(IDENTIFY, record, 40) == STATUS_PAR_ERR);
    // A mode that the unit can't play is refused, and the slot keeps its options. The active slot loads its card again.
    assert((RUN(OPTIONS, 7, LF_EMU_MODE_DRIVE, 0, 0, 0) == STATUS_NOT_IMPLEMENTED));
    assert(options[7].mode == LF_EMU_MODE_TRIM && loads == 1);
    not_supported = 0xFF;
    assert((RUN(OPTIONS, 7, LF_EMU_MODE_AUTO, 0, 0, 0) == STATUS_SUCCESS && options[7].mode == LF_EMU_MODE_AUTO));
    assert((RUN(OPTIONS, 7, LF_EMU_MODE_DRIVE, 0, 0, 0) == STATUS_SUCCESS && options[7].mode == LF_EMU_MODE_DRIVE));
    assert((RUN(OPTIONS, 0) == STATUS_SUCCESS && loads == 1));
    assert((RUN(OPTIONS, 0, LF_EMU_MODE_TRIM, 0, 0, 0) == STATUS_SUCCESS && loads == 2));

    static const uint8_t header[] = {2, 0xFF, 0xFF, 0xFB, 0xC2, 1, 2, 0, 3, 0, 4, 0, 5, 0, 6};
    static const uint8_t look[] = {0xFF, 0xFF, 0xFB, 0xC2, 6, 0xA4, 40, 0};
    assert(run(EMU_STATUS, NULL, 0) == STATUS_SUCCESS);
    assert(frame.length == sizeof(header) && memcmp(frame.data, header, sizeof(header)) == 0);
    assert((RUN(EMU_STATUS, 1) == STATUS_DEVICE_MODE_ERROR));
    look_works = true;
    assert((RUN(EMU_STATUS, 1) == STATUS_SUCCESS && frame.length == sizeof(header) + 8));
    assert(memcmp(frame.data + sizeof(header), look, sizeof(look)) == 0);
    log_count = LF_CARRIER_LOG_N;
    assert((RUN(EMU_STATUS, 0) == STATUS_SUCCESS && frame.length == sizeof(header) + 8 * LF_CARRIER_LOG_N));
    // Bit 1 of the request adds a byte behind the last look
    assert((RUN(EMU_STATUS, 2) == STATUS_SUCCESS && frame.length == sizeof(header) + 8 * LF_CARRIER_LOG_N + 1));
    assert(frame.data[frame.length - 1] == 5 && memcmp(frame.data + sizeof(header), look, sizeof(look)) == 0);
    log_count = 0;
    assert((RUN(EMU_STATUS, 2) == STATUS_SUCCESS && frame.length == sizeof(header) + 1 && frame.data[sizeof(header)] == 5));
    for (turns = 0; turns < 8; turns++) {
        assert((RUN(EMU_STATUS, 2) == STATUS_SUCCESS && frame.data[sizeof(header)] == turns));
    }
    assert((RUN(EMU_STATUS, 3) == STATUS_SUCCESS && frame.length == sizeof(header) + 8 + 1));
    look_works = false;
    assert((RUN(EMU_STATUS, 3) == STATUS_DEVICE_MODE_ERROR));
    assert((RUN(EMU_STATUS, 4) == STATUS_PAR_ERR && RUN(EMU_STATUS, 1, 1) == STATUS_PAR_ERR));
    free(slot_data);
    return 0;
}
"""

SCAN_PRELUDE = r"""
#define STATUS_LF_TAG_OK 0x40
#define STATUS_LF_TAG_NO_FOUND 0x41
#define STATUS_NOT_IMPLEMENTED 0x69

#define LF_EM410X_ELECTRA_TAG_ID_SIZE 13
static uint8_t scan_em410x(uint8_t *uid) {
    (void)uid;
    abort();
}

static uint32_t g_timeout_readem_ms = 500;
uint32_t lf_frame_timeout_ms(const protocol *p, uint32_t min_ms) {
    (void)p;
    return min_ms + 100;
}
static bool card_present;
static const lf_modulation_t *read_mod;
static bool lf_ask_read(const protocol *p, uint8_t *data, uint32_t timeout_ms) {
    assert(timeout_ms == 600);
    read_mod = &p->mod;
    if (card_present) {
        memset(data, 0x5A, p->data_size);
    }
    return card_present;
}
static bool lf_fsk_read(const protocol *p, uint8_t *data, uint32_t timeout_ms) {
    assert(p->mod.modulation == LF_MODULATION_FSK);
    return lf_ask_read(p, data, timeout_ms);
}
#define LF_PSK_CHOICES 3
#define LF_PSK_TIMEOUT_MAX_MS 4500
static bool psk_supported;
static bool lf_psk_demod_supports(const protocol *p) {
    return psk_supported && p->mod.modulation == LF_MODULATION_PSK;
}
static bool lf_psk_read(const protocol *p, uint8_t *data, uint32_t timeout_ms) {
    assert(timeout_ms == LF_PSK_CHOICES * 600);
    return lf_ask_read(p, data, 600);
}
"""

SCAN_TEST = r"""
static uint16_t scan(const uint8_t *request, uint16_t length) {
    return cmd_processor_lf_protocol_scan(0, 0, length, (uint8_t *)request)->status;
}

int main(void) {
    static const uint8_t request[] = {0, TAG_TYPE_PAC, 0};
    static const uint8_t unknown[] = {0, 99};
    // The command has another reader for this test's usual type. test_lf_em410x_types.py covers it.
    small.tag_type = TAG_TYPE_PAC;
    assert(scan(request, 1) == STATUS_PAR_ERR && scan(request, 3) == STATUS_PAR_ERR);
    assert(scan(unknown, 2) == STATUS_PAR_ERR);

    // A type without decode()
    assert(scan(request, 2) == STATUS_NOT_IMPLEMENTED && read_mod == NULL);

    small.decode = any_decode;
    assert(scan(request, 2) == STATUS_LF_TAG_NO_FOUND && frame.length == 0 && read_mod == &small.mod);
    card_present = true;
    assert(scan(request, 2) == STATUS_LF_TAG_OK && frame.length == 4 && frame.data[3] == 0x5A);
    small.mod.coding = LF_ASK_BIPHASE;
    assert(scan(request, 2) == STATUS_LF_TAG_OK);

    small.mod.modulation = LF_MODULATION_FSK;
    small.mod.coding = 0;
    assert(scan(request, 2) == STATUS_LF_TAG_OK);
    small.mod.modulation = LF_MODULATION_ASK;

    // Modulations without a reader
    small.mod.coding = LF_ASK_NRZ;
    assert(scan(request, 2) == STATUS_NOT_IMPLEMENTED && frame.length == 0);
    small.mod.modulation = LF_MODULATION_PSK;
    assert(scan(request, 2) == STATUS_NOT_IMPLEMENTED);
    psk_supported = true;
    assert(scan(request, 2) == STATUS_LF_TAG_OK);
    return 0;
}
"""

LOAD_PRELUDE = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#include "crc_utils.h"
#include "tag_base_type.h"

#define NRF_LOG_INFO(...) ((void)0)
#define NRF_LOG_ERROR(...) ((void)0)

typedef struct {
    uint16_t length;
    uint8_t *buffer;
    uint16_t *crc;
} tag_data_buffer_t;
typedef int (*tag_datas_savecb_t)(tag_specific_type_t type, tag_data_buffer_t *buffer);
typedef struct {
    void *cb_reset;
} nfc_tag_14a_handler_t;
typedef struct {
    uint16_t id;
    uint16_t key;
} fds_slot_record_map_t;

static uint8_t slot_data[40];
static uint16_t slot_crc;
static tag_data_buffer_t slot_buffer = {sizeof(slot_data), slot_data, &slot_crc};
static uint16_t record_length;
static bool refused;  // the type refuses the record
static int loads;
static int clears;
static int writes;
#define CARD_SIZE 8
static int loaded_size;  // what the save callback returns: 0 unless the type's data is loaded

static tag_data_buffer_t *get_buffer_by_tag_type(tag_specific_type_t type) {
    return type == TAG_TYPE_EM410X ? &slot_buffer : NULL;
}
static tag_sense_type_t get_sense_type_from_tag_type(tag_specific_type_t type) { (void)type; return TAG_SENSE_LF; }
static void nfc_tag_14a_set_handler(nfc_tag_14a_handler_t *handler) { (void)handler; assert(false); }
static void get_fds_map_by_slot_sense_type_for_dump(uint8_t slot, tag_sense_type_t sense, fds_slot_record_map_t *map) {
    (void)slot;
    (void)sense;
    *map = (fds_slot_record_map_t) {0};
}
static bool fds_read_sync(uint16_t id, uint16_t key, uint16_t *length, uint8_t *buffer) {
    (void)id;
    (void)key;
    const bool ok = record_length != 0 && record_length <= *length;
    *length = ok ? record_length : 0;
    memset(buffer, 0x22, *length);
    return ok;
}
static bool tag_emulation_load_by_buffer(tag_specific_type_t type, bool update_crc) {
    (void)type;
    loads++;
    if (refused) {
        return false;
    }
    loaded_size = CARD_SIZE;
    if (update_crc) {
        calc_14a_crc_lut(slot_data, CARD_SIZE, (uint8_t *)&slot_crc);
    }
    return update_crc;
}
static void lf_tag_data_clear(void) {
    clears++;
    loaded_size = 0;
}
static int save_size(tag_specific_type_t type, tag_data_buffer_t *buffer) {
    (void)type;
    (void)buffer;
    return loaded_size;
}
static tag_datas_savecb_t get_data_savecb_from_tag_type(tag_specific_type_t type) { (void)type; return save_size; }
static bool fds_write_sync(uint16_t id, uint16_t key, uint16_t length, void *buffer) {
    (void)id;
    (void)key;
    assert(length == CARD_SIZE && buffer == slot_data);
    writes++;
    return true;
}
"""

LOAD_TEST = r"""
int main(void) {
    // No record, a short one, one that fills the buffer, and one that is too long
    static const struct {
        uint16_t record;
        uint16_t expected;
    } cases[] = {{0, 0}, {8, 8}, {40, 40}, {44, 0}};
    for (size_t c = 0; c < sizeof(cases) / sizeof(cases[0]); c++) {
        memset(slot_data, 0x11, sizeof(slot_data));  // another slot's card
        loads = clears = 0;
        record_length = cases[c].record;
        load_data_by_tag_type(0, TAG_SENSE_LF, TAG_TYPE_EM410X);
        for (uint16_t i = 0; i < sizeof(slot_data); i++) {
            assert(slot_data[i] == (i < cases[c].expected ? 0x22 : 0x00));
        }
        assert(loads == (cases[c].expected != 0) && clears == (cases[c].expected == 0));
    }
    // A type that another firmware saved
    clears = 0;
    load_data_by_tag_type(0, TAG_SENSE_LF, (tag_specific_type_t)399);
    assert(clears == 1);
    return 0;
}
"""

SAVE_TEST = r"""
int main(void) {
    // The slot has no record, or one that the type refuses
    for (int refuse = 0; refuse < 2; refuse++) {
        refused = false;
        record_length = CARD_SIZE;
        load_data_by_tag_type(0, TAG_SENSE_LF, TAG_TYPE_EM410X);
        uint8_t card[CARD_SIZE];
        memcpy(card, slot_data, sizeof(card));
        writes = 0;
        save_data_by_tag_type(0, TAG_TYPE_EM410X);
        assert(writes == 0);  // the card is in flash already

        refused = refuse;
        record_length = refuse ? CARD_SIZE : 0;
        load_data_by_tag_type(1, TAG_SENSE_LF, TAG_TYPE_EM410X);
        save_data_by_tag_type(1, TAG_TYPE_EM410X);
        assert(writes == 0);  // nothing was set in this slot

        // Set the first slot's card in this one, as the set commands do
        refused = false;
        memcpy(slot_data, card, sizeof(card));
        tag_emulation_load_by_buffer(TAG_TYPE_EM410X, false);
        save_data_by_tag_type(1, TAG_TYPE_EM410X);
        assert(writes == 1);
    }
    return 0;
}
"""


def source_text(path, start, end):
    """The text of a firmware file from the line that starts with `start` up to the one that starts with `end`"""
    source = (SOURCE_ROOT / path).read_text()
    begin = source.index("\n" + start) + 1
    return source[begin : source.index("\n" + end, begin) + 1]


class TestLfCommands(unittest.TestCase):
    def test_emulation_commands(self):
        handlers = source_text(
            "app_cmd.c",
            "#define LF_PROTOCOL_TYPE_SIZE",
            "static void change_slot_auto(",
        ) + source_text(
            "app_cmd.c",
            "// The thin codec that the request names",
            "static nfc_tag_14a_coll_res_reference_t *get_coll_res_data(",
        )
        compile_and_run(
            PRELUDE + handlers + TEST,
            sources=(
                "protocols/thin/lf_raw.c",
                "protocols/lf_protocol.c",
                "utils/lf_modulation.c",
                "utils/lf_wave.c",
            ),
            cflags=(
                "-Wno-unused-parameter",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
            ),
        )

    def test_scan_command(self):
        code = (
            source_text(
                "app_cmd.c",
                "#define LF_PROTOCOL_TYPE_SIZE",
                "static void change_slot_auto(",
            )
            + source_text(
                "rfid/reader/lf/lf_reader_main.c",
                "uint8_t scan_lf_protocol(",
                "/**\n * Write any thin codec's card data",
            )
            + source_text(
                "app_cmd.c",
                "static data_frame_tx_t *cmd_processor_lf_protocol_scan(",
                "static data_frame_tx_t *cmd_processor_lf_protocol_write_to_t55xx(",
            )
        )
        compile_and_run(
            PRELUDE + SCAN_PRELUDE + code + SCAN_TEST,
            sources=(
                "protocols/thin/lf_raw.c",
                "protocols/lf_protocol.c",
                "utils/lf_modulation.c",
                "utils/lf_wave.c",
            ),
            cflags=(
                "-Wno-unused-parameter",
                "-Wno-unused-function",
                "-Wno-unused-variable",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
            ),
        )

    def test_load_leaves_no_other_card_in_the_buffer(self):
        load = source_text(
            "rfid/nfctag/tag_emulation.c",
            "static void clear_emulated_card(",
            "/**\n * Save data according to the type",
        )
        # The fakes for the save aren't used here
        compile_and_run(
            LOAD_PRELUDE + load + LOAD_TEST,
            sources=("../../crc_utils.c",),
            cflags=("-Wno-unused-function",),
        )

    def test_card_set_after_a_failed_load_is_saved(self):
        load_and_save = source_text(
            "rfid/nfctag/tag_emulation.c",
            "static void clear_emulated_card(",
            "/**\n * Delete data according to the type",
        )
        compile_and_run(
            LOAD_PRELUDE + load_and_save + SAVE_TEST, sources=("../../crc_utils.c",)
        )


if __name__ == "__main__":
    unittest.main()
