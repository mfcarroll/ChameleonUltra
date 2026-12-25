#!/usr/bin/env python3
"""
Host tests for EM410x at RF/16 and RF/32 outside the codec: the generic scan command and the copy button.

Both take their function's text from the firmware and run it with a fake EM410x reader and a fake slot.
"""

import unittest

from lf_host import compile_and_run
from test_lf_commands import source_text

PRELUDE = r"""
#include <assert.h>
#include <string.h>

#include "protocols/protocols.h"

#define STATUS_LF_TAG_OK 0x40
#define STATUS_LF_TAG_NO_FOUND 0x41
#define STATUS_PAR_ERR 0x60
#define STATUS_NOT_IMPLEMENTED 0x69
#define LF_EM410X_TAG_ID_SIZE 5
#define LF_EM410X_ELECTRA_TAG_ID_SIZE 13
#define LF_PROTOCOL_TYPE_SIZE 2

// What the EM410x reader finds. 0: no card
static uint16_t card_type;
static bool adv_paused;
static bool scanned_while_paused;
static uint8_t scan_em410x(uint8_t *uid) {
    scanned_while_paused = adv_paused;
    if (card_type == 0) {
        return STATUS_LF_TAG_NO_FOUND;
    }
    uid[0] = card_type >> 8;
    uid[1] = (uint8_t)card_type;
    memset(uid + 2, 0x11, card_type == TAG_TYPE_EM410X_ELECTRA ? 13 : 5);
    return STATUS_LF_TAG_OK;
}

// The types that a slot can emulate
static bool rates_listed = true;
const protocol *lf_protocol_find(tag_specific_type_t type) {
    static const protocol rf16 = {.tag_type = TAG_TYPE_EM410X_16, .data_size = 5};
    static const protocol rf32 = {.tag_type = TAG_TYPE_EM410X_32, .data_size = 5};
    static const protocol rf64 = {.tag_type = TAG_TYPE_EM410X, .data_size = 5};
    return type == TAG_TYPE_EM410X ? &rf64
           : !rates_listed ? NULL : type == TAG_TYPE_EM410X_16 ? &rf16 : type == TAG_TYPE_EM410X_32 ? &rf32 : NULL;
}
"""

SCAN_PRELUDE = r"""
typedef struct {
    uint16_t status;
    uint16_t length;
    uint8_t data[64];
} data_frame_tx_t;
static data_frame_tx_t frame;
static data_frame_tx_t *data_frame_make(uint16_t cmd, uint16_t status, uint16_t length, uint8_t *data) {
    (void)cmd;
    frame.status = status;
    frame.length = length;
    if (length > 0) {
        memcpy(frame.data, data, length);
    }
    return &frame;
}
static const protocol *get_lf_protocol(uint16_t length, const uint8_t *data) {
    return length < 2 ? NULL : lf_protocol_find((tag_specific_type_t)(data[0] << 8 | data[1]));
}
// The reader for thin codecs, which this test doesn't cover
static const protocol *shared_reader_type;
static uint8_t scan_lf_protocol(const protocol *p, uint8_t *data) {
    (void)data;
    shared_reader_type = p;
    return STATUS_NOT_IMPLEMENTED;
}
"""

SCAN_TEST = r"""
static uint16_t scan(uint8_t type) {
    uint8_t request[] = {0, type};
    return cmd_processor_lf_protocol_scan(0, 0, sizeof(request), request)->status;
}

int main(void) {
    static const uint8_t id[5] = {0x11, 0x11, 0x11, 0x11, 0x11};
    for (uint8_t type = TAG_TYPE_EM410X_16; type <= TAG_TYPE_EM410X_32; type++) {
        card_type = type;
        assert(scan(type) == STATUS_LF_TAG_OK && frame.length == 5 && memcmp(frame.data, id, 5) == 0);
        // Another EM410x card, or no card
        const uint16_t others[] = {
            0, TAG_TYPE_EM410X_ELECTRA, TAG_TYPE_EM410X_64,
            type == TAG_TYPE_EM410X_16 ? TAG_TYPE_EM410X_32 : TAG_TYPE_EM410X_16,
        };
        for (size_t i = 0; i < sizeof(others) / sizeof(others[0]); i++) {
            card_type = others[i];
            assert(scan(type) == STATUS_LF_TAG_NO_FOUND && frame.length == 0);
        }
    }
    assert(scan(99) == STATUS_PAR_ERR && shared_reader_type == NULL);
    assert(scan(TAG_TYPE_EM410X) == STATUS_NOT_IMPLEMENTED && shared_reader_type->tag_type == TAG_TYPE_EM410X);
    return 0;
}
"""

COPY_PRELUDE = r"""
#include <stdlib.h>

// The function leaves out some semicolons after these
#define NRF_LOG_INFO(...) ((void)0);
#define NRF_LOG_ERROR(...) ((void)0);
#define TAG_SENSE_LF 1

typedef struct {
    uint16_t length;
    uint8_t *buffer;
} tag_data_buffer_t;
typedef struct {
    uint16_t id;
    uint16_t key;
} fds_slot_record_map_t;

static uint8_t slot_data[40];
static tag_data_buffer_t slot_buffer = {sizeof(slot_data), slot_data};
static tag_specific_type_t slot_type;
static tag_specific_type_t loaded;
static tag_data_buffer_t *get_buffer_by_tag_type(tag_specific_type_t type) { (void)type; return &slot_buffer; }
static void tag_emulation_change_type(uint8_t slot, tag_specific_type_t type) {
    assert(slot == 3);
    slot_type = type;
}
static bool tag_emulation_load_by_buffer(tag_specific_type_t type, bool update_crc) {
    (void)update_crc;
    loaded = type;
    return true;
}
static void get_fds_map_by_slot_sense_type_for_nick(uint8_t slot, int sense, fds_slot_record_map_t *map) {
    (void)slot;
    (void)sense;
    *map = (fds_slot_record_map_t) {0};
}
static bool fds_write_sync(uint16_t id, uint16_t key, uint16_t length, void *data) {
    (void)id;
    (void)key;
    (void)length;
    (void)data;
    return true;
}
static uint8_t pauses;
static uint8_t resumes;
static bool can_pause = true;
static bool advertising_pause(void) {
    pauses++;
    adv_paused = can_pause;
    return can_pause;
}
static void advertising_resume(void) {
    assert(adv_paused);
    resumes++;
    adv_paused = false;
}
static void offline_status_ok(void) {}
static void offline_status_error(void) {}

// The other types' readers
#define LF_HIDPROX_TAG_ID_SIZE 13
#define LF_IOPROX_TAG_ID_SIZE 16
#define LF_PARADOX_TAG_ID_SIZE 6
#define LF_VIKING_TAG_ID_SIZE 4
#define LF_JABLOTRON_TAG_ID_SIZE 5
#define scan_hidprox(data, hint) ((void)(data), abort(), 0)
#define scan_ioprox(data, hint) ((void)(data), abort(), 0)
#define scan_paradox(data) ((void)(data), abort(), 0)
#define scan_viking(data) ((void)(data), abort(), 0)
#define scan_jablotron(data) ((void)(data), abort(), 0)
"""

COPY_TEST = r"""
// Copies a card to a slot and returns the slot's type
static uint16_t copy(uint16_t card, uint16_t slot) {
    card_type = card;
    slot_type = slot;
    loaded = 0;
    pauses = resumes = 0;
    memset(slot_data, 0, sizeof(slot_data));
    btn_fn_copy_lf(3, slot);
    // BLE advertising is paused for the read and comes back, whether or not a card was found
    assert(pauses == 1 && resumes == can_pause && scanned_while_paused == can_pause);
    assert(card == 0 ? loaded == 0 && slot_data[0] == 0 : loaded == slot_type && slot_data[4] == 0x11);
    return slot_type;
}

int main(void) {
    static const uint16_t slots[] = {TAG_TYPE_EM410X, TAG_TYPE_EM410X_16, TAG_TYPE_EM410X_32, TAG_TYPE_EM410X_ELECTRA};
    for (size_t i = 0; i < sizeof(slots) / sizeof(slots[0]); i++) {
        assert(copy(TAG_TYPE_EM410X_64, slots[i]) == TAG_TYPE_EM410X);
        assert(copy(TAG_TYPE_EM410X_16, slots[i]) == TAG_TYPE_EM410X_16);
        assert(copy(TAG_TYPE_EM410X_32, slots[i]) == TAG_TYPE_EM410X_32);
        assert(copy(TAG_TYPE_EM410X_ELECTRA, slots[i]) == TAG_TYPE_EM410X_ELECTRA);
        // No card: the slot keeps its type and its data
        assert(copy(0, slots[i]) == slots[i]);
    }
    // Advertising that doesn't run, so there is nothing to resume
    can_pause = false;
    assert(copy(0, TAG_TYPE_EM410X) == TAG_TYPE_EM410X);
    can_pause = true;
    // A type that the button can't read
    pauses = resumes = 0;
    btn_fn_copy_lf(3, TAG_TYPE_PAC);
    assert(pauses == resumes);
    // A build whose slots can't emulate these rates
    rates_listed = false;
    assert(copy(TAG_TYPE_EM410X_32, TAG_TYPE_EM410X) == TAG_TYPE_EM410X);
    return 0;
}
"""


class TestEm410xTypes(unittest.TestCase):
    def test_scan_command(self):
        handler = source_text(
            "app_cmd.c",
            "static data_frame_tx_t *cmd_processor_lf_protocol_scan(",
            "static data_frame_tx_t *cmd_processor_lf_protocol_write_to_t55xx(",
        )
        compile_and_run(
            PRELUDE + SCAN_PRELUDE + handler + SCAN_TEST,
            cflags=("-Wno-unused-parameter",),
        )

    def test_copy_button(self):
        copy = source_text(
            "app_main.c",
            "static tag_specific_type_t em410x_slot_type(",
            "static void btn_fn_copy_hf(",
        )
        compile_and_run(PRELUDE + COPY_PRELUDE + copy + COPY_TEST)


if __name__ == "__main__":
    unittest.main()
