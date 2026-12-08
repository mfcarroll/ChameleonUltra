#include "lf_fsk_preset.h"

#include <string.h>

#include "app_status.h"
#include "fds_util.h"
#include "lf_tag_em.h"
#include "nrf.h"
#include "tag_emulation.h"

#define PRESET_SLOTS (8)
#define PRESET_FDS_FILE_ID (0x1F00)  // the research presets' record, outside the ranges in fds_ids.h
#define PRESET_FDS_RECORD_KEY (0x1)
#define PRESET_REPLY_VERSION (1u)

static uint8_t m_presets[PRESET_SLOTS] __ALIGN(4);  // 0xFF: unset
static bool m_presets_loaded = false;

// Fields detected per slot since a cold power-on or a clear, kept through sleep, so a tester can see afterwards whether
// the reader's field was seen at all.
#define FIELDS_MAGIC (0x45584631u)
static __attribute__((section(".noinit_fskpreset"))) struct {
    uint32_t magic;
    uint16_t fields[PRESET_SLOTS];
} m_fields;

static bool preset_ok(uint8_t p) {
    const uint8_t mode = p & LF_FSK_MODE_MASK;
    const uint8_t flags = LF_FSK_EXACT_BITS | LF_FSK_NO_WATCH | LF_FSK_FAST_START;
    const uint8_t quick_flags = LF_FSK_EMULATE_FIRST | LF_FSK_QUICK_LEARN | LF_FSK_RECHECK;
    if (mode > LF_FSK_QUICK || (mode != LF_FSK_QUICK && (p & quick_flags))) {
        return false;
    }
    return (p & ~(LF_FSK_MODE_MASK | flags | quick_flags)) == 0;
}

static void presets_load(void) {
    uint16_t len = sizeof(m_presets);
    if (!fds_read_sync(PRESET_FDS_FILE_ID, PRESET_FDS_RECORD_KEY, &len, m_presets) || len != sizeof(m_presets)) {
        memset(m_presets, 0xFF, sizeof(m_presets));
    }
    m_presets_loaded = true;
}

uint8_t lf_fsk_default_preset(uint8_t slot) {
    if (slot >= PRESET_SLOTS) {
        return LF_FSK_DEFAULT_OTHER;
    }
    tag_slot_specific_type_t types;
    tag_emulation_get_specific_types_by_slot(slot, &types);
    return (types.tag_lf == TAG_TYPE_HID_PROX || types.tag_lf == TAG_TYPE_PARADOX) ? LF_FSK_DEFAULT_HIDPROX
                                                                                   : LF_FSK_DEFAULT_OTHER;
}

uint8_t lf_fsk_preset(uint8_t slot) {
    if (!m_presets_loaded) {
        if (__get_IPSR() != 0) {
            return lf_fsk_default_preset(slot);  // flash reads only from thread mode (the load callback runs first)
        }
        presets_load();
    }
    if (slot >= PRESET_SLOTS || !preset_ok(m_presets[slot])) {
        return lf_fsk_default_preset(slot);
    }
    return m_presets[slot];
}

void lf_fsk_note_field(void) {
    const uint8_t slot = tag_emulation_get_slot();
    if (m_fields.magic != FIELDS_MAGIC) {
        memset(&m_fields, 0, sizeof(m_fields));
        m_fields.magic = FIELDS_MAGIC;
    }
    if (slot < PRESET_SLOTS && m_fields.fields[slot] < 0xFFFF) {
        m_fields.fields[slot]++;
    }
}

static uint16_t put_u16(uint8_t *o, uint16_t n, uint16_t v) {
    o[n++] = (uint8_t)(v >> 8);
    o[n++] = (uint8_t)v;
    return n;
}

static uint16_t put_u32(uint8_t *o, uint16_t n, uint32_t v) {
    n = put_u16(o, n, (uint16_t)(v >> 16));
    return put_u16(o, n, (uint16_t)v);
}

// Reply (big-endian), the research reply's layout so its pages read it, with mode 9's parts zero:
//   version u8 (1), active slot u8, the active slot's default preset u8, 0 u8,
//   drive requested u8, drive active u8 (0 LF_MOD, 1 U1), trim requested s16, trim applied s16, frame ticks u32,
//   14 u8 + 14 zero bytes,
//   then per slot (8 x 18 bytes): stored preset u8 (0xFF unset), preset in use u8, the slot's LF type u16,
//   fields seen u16, 13 zero bytes.
// What quick learn learned is command 3130's.
uint16_t lf_fsk_preset_command(const uint8_t *req, uint16_t len, uint8_t *o, uint16_t *status) {
    *status = STATUS_SUCCESS;
    lf_fsk_preset(0);  // the presets loaded (thread mode)
    if (len == 1 && req[0] == 0xC1) {
        memset(&m_fields, 0, sizeof(m_fields));
        m_fields.magic = FIELDS_MAGIC;
        lf_tag_em_quick_clear();
    } else if (len == 2) {
        if (req[0] >= PRESET_SLOTS || (!preset_ok(req[1]) && req[1] != 0xFF)) {
            *status = STATUS_PAR_ERR;
            return 0;
        }
        m_presets[req[0]] = req[1];
        if (!fds_write_sync(PRESET_FDS_FILE_ID, PRESET_FDS_RECORD_KEY, sizeof(m_presets), m_presets)) {
            *status = STATUS_FLASH_WRITE_FAIL;
            return 0;
        }
    } else if (len != 0) {
        *status = STATUS_PAR_ERR;
        return 0;
    }

    uint16_t n = 0;
    o[n++] = PRESET_REPLY_VERSION;
    o[n++] = tag_emulation_get_slot();
    o[n++] = lf_fsk_default_preset(tag_emulation_get_slot());  // the active slot's
    o[n++] = 0;
    lf_tag_em_fsk_state_t st;
    lf_tag_em_fsk_state(&st);
    o[n++] = st.drive_req;
    o[n++] = st.drive_act;
    n = put_u16(o, n, (uint16_t)st.trim_req);
    n = put_u16(o, n, (uint16_t)st.trim_act);
    n = put_u32(o, n, st.frame_ticks);
    o[n++] = 14;
    memset(&o[n], 0, 14);
    n += 14;
    const bool fields_ok = m_fields.magic == FIELDS_MAGIC;
    for (uint8_t s = 0; s < PRESET_SLOTS; s++) {
        tag_slot_specific_type_t types;
        tag_emulation_get_specific_types_by_slot(s, &types);
        o[n++] = m_presets[s];
        o[n++] = lf_fsk_preset(s);
        n = put_u16(o, n, (uint16_t)types.tag_lf);
        n = put_u16(o, n, fields_ok ? m_fields.fields[s] : 0);
        memset(&o[n], 0, 12);  // the research layout's 18 bytes a slot
        n += 12;
    }
    return n;
}
