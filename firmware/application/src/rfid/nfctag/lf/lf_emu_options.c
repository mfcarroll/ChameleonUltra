#include "lf_emu_options.h"

#include <string.h>

#include "fds_ids.h"
#include "fds_util.h"
#include "tag_emulation.h"

#define LF_EMU_OPTIONS_VERSION (1)

// The flash record. Raise the version if the layout changes.
typedef struct {
    uint8_t version;
    uint8_t reserved[3];
    lf_emu_slot_options_t slot[TAG_MAX_SLOT_NUM];
} lf_emu_options_t;

_Static_assert(sizeof(lf_emu_options_t) == 36, "the flash record's layout changed");

// FDS needs word-aligned data
static lf_emu_options_t m_options __attribute__((aligned(4)));
static volatile bool m_changed = false;

static bool options_valid(const lf_emu_slot_options_t *options) {
#if defined(PROJECT_CHAMELEON_LITE)
    if (options->mode == LF_EMU_MODE_DRIVE) {
        return false;
    }
#endif
    const uint8_t start = LF_EMU_LATE_START | LF_EMU_EARLY_START;
    return options->mode <= LF_EMU_MODE_AUTO && !(options->flags & ~(LF_EMU_LEARNED_VALID | start | 0x80 | 0x40 | 0x20)) &&
           (options->flags & start) != start;
}

void lf_emu_options_load(void) {
    uint16_t length = sizeof(m_options);
    m_changed = false;
    bool ok = fds_read_sync(FDS_LF_EMU_OPTIONS_FILE_ID, FDS_LF_EMU_OPTIONS_RECORD_KEY, &length, (uint8_t *)&m_options) &&
              length == sizeof(m_options) && m_options.version == LF_EMU_OPTIONS_VERSION;
    for (uint8_t i = 0; ok && i < TAG_MAX_SLOT_NUM; i++) {
        ok = options_valid(&m_options.slot[i]);
    }
    if (!ok) {
        memset(&m_options, 0, sizeof(m_options));
        m_options.version = LF_EMU_OPTIONS_VERSION;
    }
}

void lf_emu_options_save(void) {
    if (!m_changed) {
        return;
    }
    // A field that ends during the write can change the options. The copy stays whole for FDS, and the change is still
    // there for the next save, because the flag goes first.
    m_changed = false;
    lf_emu_options_t copy __attribute__((aligned(4))) = m_options;
    if (!fds_write_sync(FDS_LF_EMU_OPTIONS_FILE_ID, FDS_LF_EMU_OPTIONS_RECORD_KEY, sizeof(copy), &copy)) {
        m_changed = true;
    }
}

lf_emu_slot_options_t lf_emu_options_get(uint8_t slot) {
    return slot < TAG_MAX_SLOT_NUM ? m_options.slot[slot] : (lf_emu_slot_options_t) {0};
}

bool lf_emu_options_set(uint8_t slot, lf_emu_slot_options_t options) {
    if (slot >= TAG_MAX_SLOT_NUM || !options_valid(&options)) {
        return false;
    }
    if (memcmp(&m_options.slot[slot], &options, sizeof(options)) != 0) {
        m_options.slot[slot] = options;
        m_changed = true;
    }
    return true;
}
