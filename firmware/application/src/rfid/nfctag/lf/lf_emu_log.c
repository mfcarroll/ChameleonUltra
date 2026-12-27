#include "lf_emu_log.h"

#include <string.h>

#define MAGIC (0x4C454C31u)

// After a restart the contents are kept, and app_main.c fills the region with 0xFF at a first power-up
#ifdef __ELF__
#define KEPT __attribute__((section(".noinit_lf_emu_log")))
#else
#define KEPT  // a host test on a Mac
#endif
static KEPT struct {
    uint32_t magic;
    struct {
        uint16_t total;
        lf_emu_visit_t visit[LF_EMU_LOG_VISITS];
    } slot[LF_EMU_LOG_SLOTS];
} m_log;

// These start again with the unit
static bool m_any;            // a field has ended since the start, so m_field_end_ms is valid
static bool m_in_field;
static uint8_t m_slot;        // of the current or last visit
static uint32_t m_visit_start_ms;
static uint32_t m_field_end_ms;
static enum { TURN_NONE, TURN_STOCK, TURN_DRIVE } m_turn;
static uint32_t m_turn_start_ms;

static uint16_t sat16(uint32_t value) {
    return value > UINT16_MAX ? UINT16_MAX : (uint16_t)value;
}

static void count(uint8_t *counter) {
    *counter += *counter < UINT8_MAX;
}

static void check(void) {
    if (m_log.magic != MAGIC) {
        lf_emu_log_clear();
    }
}

static lf_emu_visit_t *visit(void) {
    return &m_log.slot[m_slot].visit[(uint16_t)(m_log.slot[m_slot].total - 1u) % LF_EMU_LOG_VISITS];
}

static void end_turn(uint32_t now) {
    if (m_turn == TURN_DRIVE) {
        lf_emu_visit_t *v = visit();
        const uint32_t ms = now - m_turn_start_ms;
        v->drive_ms = sat16(v->drive_ms + ms);
        if (ms > v->longest_drive_ms) {
            v->longest_drive_ms = sat16(ms);
        }
    }
    m_turn = TURN_NONE;
}

void lf_emu_log_field(uint8_t slot, uint8_t mode, uint8_t flags, int16_t learned_ppm) {
    if (slot >= LF_EMU_LOG_SLOTS) {
        return;
    }
    check();
    const uint32_t now = lf_emu_log_now_ms();
    const uint32_t gap = now - m_field_end_ms;
    if (!m_any || slot != m_slot || gap >= LF_EMU_LOG_NEW_VISIT_MS || m_log.slot[m_slot].total == 0) {
        m_slot = slot;
        // A ring index from `total` needs a wrap at a multiple of the ring's size
        uint16_t *total = &m_log.slot[slot].total;
        *total = *total == UINT16_MAX / LF_EMU_LOG_VISITS * LF_EMU_LOG_VISITS ? LF_EMU_LOG_VISITS + 1u : *total + 1u;
        *visit() = (lf_emu_visit_t) {
            .gap_ds = !m_any ? LF_EMU_LOG_AFTER_START : gap / 100u >= LF_EMU_LOG_AFTER_START ? LF_EMU_LOG_AFTER_START - 1u : (uint16_t)(gap / 100u),
            .mode = mode,
            .flags = flags,
            .learned_ppm = learned_ppm,
        };
        m_visit_start_ms = now;
    }
    count(&visit()->fields);
    m_in_field = true;
    m_turn = TURN_NONE;
}

void lf_emu_log_play(bool drives, int32_t trim_ppm10) {
    if (!m_in_field) {
        return;
    }
    lf_emu_visit_t *v = visit();
    if (drives) {
        v->drive_ppm = (int16_t)(trim_ppm10 / 10);
    }
    if (m_turn == (drives ? TURN_DRIVE : TURN_STOCK)) {
        return;
    }
    const uint32_t now = lf_emu_log_now_ms();
    end_turn(now);
    m_turn = drives ? TURN_DRIVE : TURN_STOCK;
    m_turn_start_ms = now;
    count(drives ? &v->drive_turns : &v->stock_turns);
}

void lf_emu_log_look(bool ok, int32_t ppm10, uint16_t ripple) {
    if (!m_in_field) {
        return;
    }
    lf_emu_visit_t *v = visit();
    count(&v->looks);
    if (!ok) {
        count(&v->refused);
        return;
    }
    v->look_ppm = (int16_t)(ppm10 / 10);
    if (ripple > v->ripple) {
        v->ripple = ripple;
    }
}

void lf_emu_log_field_lost(void) {
    if (!m_in_field) {
        return;
    }
    const uint32_t now = lf_emu_log_now_ms();
    end_turn(now);
    visit()->ms = sat16(now - m_visit_start_ms);
    m_field_end_ms = now;
    m_in_field = false;
    m_any = true;
}

void lf_emu_log_clear(void) {
    memset(&m_log, 0, sizeof(m_log));
    m_log.magic = MAGIC;
    m_in_field = false;
}

uint8_t lf_emu_log_get(uint8_t slot, lf_emu_visit_t visits[LF_EMU_LOG_VISITS], uint16_t *total) {
    *total = 0;
    if (slot >= LF_EMU_LOG_SLOTS) {
        return 0;
    }
    check();
    const uint16_t n = m_log.slot[slot].total;
    const uint8_t count = n < LF_EMU_LOG_VISITS ? (uint8_t)n : LF_EMU_LOG_VISITS;
    for (uint8_t i = 0; i < count; i++) {
        visits[i] = m_log.slot[slot].visit[(uint16_t)(n - count + i) % LF_EMU_LOG_VISITS];
    }
    *total = n;
    return count;
}
