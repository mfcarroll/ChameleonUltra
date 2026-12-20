#include "flash_log.h"

#include <string.h>

#include "flash_log_port.h"

#ifdef FLASH_LOG_HOST_TEST
#define LOCK()   {
#define UNLOCK() }
#define RETAINED
#define WDT_FEED()
#else
#include "app_util_platform.h"
#include "bsp_wdt.h"
#define LOCK()   CRITICAL_REGION_ENTER()
#define UNLOCK() CRITICAL_REGION_EXIT()
// The retained noinit RAM survives System OFF and the reset a USB wake causes. field_measure_noinit_wipe() fills it
// with 0xFF at a first power-up or after a flash, which makes the store's header invalid, and keeps it after a crash.
#define RETAINED __attribute__((section(".noinit_fprobe")))
#define WDT_FEED() bsp_wdt_feed()
#endif

// ---- The flash format, shared with lf_ia_trace.c ------------------------------------------------------------------
//
// The area starts with a 16-byte start block: START_MAGIC, FORMAT (u16), 0 (u16), the stream's capacity (u32), 0 (u32).
// The stream of entries follows it, and the rest of the area is erased (all ones).
//
// An entry is a whole number of words: a header word (ENTRY_MAGIC, its type, its length in words, 0), the payload
// padded with zeros, and a trailer word (the CRC-16/CCITT of everything before the trailer, the length again, 0). The
// trailer's zero byte means an entry never ends in an erased word, so the stream's end is the area's last word that is
// not all ones.
//
// A change to any of this needs the same change in lf_ia_trace.c, lf_ia_trace.py and both pages, or the builds erase
// each other's logs.
#define FORMAT          (1u)
#define START_MAGIC     (0x4C41494Cu)  // "LIAL"
#define START_BYTES     (16u)
#define ENTRY_MAGIC     (0xA0u + FORMAT)
#define ENTRY_MAX_WORDS (255u)         // the header's length byte

#ifndef GIT_VERSION
#define GIT_VERSION "unknown"
#endif

// Bytes per write while quiet. The CPU halts for each word, so a field that comes on meanwhile waits for the piece to
// finish: 16 words, about 0.7 ms.
#define PIECE_QUIET (64u)
#define PIECE_SLEEP (1024u)
#define MAX_FAILS   (8u)

// The store's check compares its size, so FLASH_LOG_RAM_BYTES can change without a new version.
#define STORE_MAGIC   (0x31474C46u)  // "FLG1"
#define STORE_VERSION (1u)

typedef struct {
    uint32_t magic;
    uint16_t version;
    uint16_t size;
    uint8_t state;
    uint8_t flags;
    uint16_t recover_bad;
    uint32_t dropped;
    uint32_t erase_next;  // the next page to check, while erasing
    // The stream: bytes [0, saved) are in flash, [saved, head) in ram, at their offset modulo FLASH_LOG_RAM_BYTES.
    uint32_t saved;
    uint32_t head;
    uint8_t ram[FLASH_LOG_RAM_BYTES];
} store_t;

static RETAINED store_t m_store;

enum { OP_NONE, OP_WRITE, OP_ERASE, OP_START };
static uint8_t m_op;
static uint32_t m_op_len;
static uint32_t m_op_gen;
static volatile bool m_op_done;
static volatile bool m_op_ok;
static uint32_t m_gen;   // a clear changes it, so an operation started before the clear is ignored
static uint8_t m_fails;  // operations in a row that failed
static uint32_t m_wbuf[PIECE_SLEEP / 4u];

static const uint16_t m_crc_nibble[16] = {
    0x0000, 0x1021, 0x2042, 0x3063, 0x4084, 0x50A5, 0x60C6, 0x70E7,
    0x8108, 0x9129, 0xA14A, 0xB16B, 0xC18C, 0xD1AD, 0xE1CE, 0xF1EF,
};

static uint16_t crc16_byte(uint16_t c, uint8_t b) {
    c = (uint16_t)(c << 4) ^ m_crc_nibble[((c >> 12) ^ (b >> 4)) & 0xFu];
    return (uint16_t)(c << 4) ^ m_crc_nibble[((c >> 12) ^ b) & 0xFu];
}

static uint16_t crc16(const uint8_t *p, size_t n) {
    uint16_t c = 0xFFFF;
    for (size_t i = 0; i < n; i++) {
        c = crc16_byte(c, p[i]);
    }
    return c;
}

static void put16(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static void put32(uint8_t *p, uint32_t v) {
    put16(p, v);
    put16(p + 2, v >> 16);
}

static uint16_t get16(const uint8_t *p) {
    return (uint16_t)(p[0] | p[1] << 8);
}

static uint32_t get32(const uint8_t *p) {
    return get16(p) | (uint32_t)get16(p + 2) << 16;
}

static uint32_t capacity(void) {
    return flash_log_port_size() - START_BYTES;
}

static bool store_valid(void) {
    return m_store.magic == STORE_MAGIC && m_store.version == STORE_VERSION && m_store.size == sizeof(store_t);
}

static void store_reset(void) {
    memset(&m_store, 0, offsetof(store_t, ram));
    m_store.magic = STORE_MAGIC;
    m_store.version = STORE_VERSION;
    m_store.size = sizeof(store_t);
    m_store.state = flash_log_port_base() ? FLASH_LOG_ERASING : FLASH_LOG_BROKEN;
}

// ---- Appending ------------------------------------------------------------------------------------------------------

static void ram_put(uint32_t at, uint8_t b, uint16_t *crc) {
    m_store.ram[at % FLASH_LOG_RAM_BYTES] = b;
    if (crc) {
        *crc = crc16_byte(*crc, b);
    }
}

bool flash_log_append(uint8_t type, const void *payload, uint32_t len) {
    const uint32_t words = 2u + (len + 3u) / 4u;
    const uint32_t n = 4u * words;
    const uint8_t *p = payload;
    bool ok = false;
    LOCK();
    if (!store_valid()) {
        store_reset();
    }
    if (words <= ENTRY_MAX_WORDS && FLASH_LOG_RAM_BYTES - (m_store.head - m_store.saved) >= n) {
        // Framed in place, so an entry from an interrupt needs no buffer on its stack.
        uint32_t at = m_store.head;
        uint16_t crc = 0xFFFF;
        ram_put(at++, ENTRY_MAGIC, &crc);
        ram_put(at++, type, &crc);
        ram_put(at++, (uint8_t)words, &crc);
        ram_put(at++, 0, &crc);
        for (uint32_t i = 0; i < len; i++) {
            ram_put(at++, p[i], &crc);
        }
        for (uint32_t i = len; i < n - 8u; i++) {
            ram_put(at++, 0, &crc);
        }
        ram_put(at++, (uint8_t)crc, NULL);
        ram_put(at++, (uint8_t)(crc >> 8), NULL);
        ram_put(at++, (uint8_t)words, NULL);
        ram_put(at++, 0, NULL);
        m_store.head += n;
        ok = true;
    } else {
        m_store.dropped++;
    }
    UNLOCK();
    return ok;
}

static void append_firmware(void) {
    uint8_t p[32] = {0};
    const size_t n = strlen(GIT_VERSION) < sizeof(p) - 1u ? strlen(GIT_VERSION) : sizeof(p) - 1u;
    memcpy(p, GIT_VERSION, n);
    flash_log_append(FLASH_LOG_E_FIRMWARE, p, (uint32_t)((n + 4u) & ~3u));  // at least one NUL
}

uint32_t flash_log_room(void) {
    uint32_t used, pending;
    uint8_t state;
    LOCK();
    used = m_store.saved;
    pending = m_store.head - m_store.saved;
    state = m_store.state;
    UNLOCK();
    if (state == FLASH_LOG_ERASING) {
        used = 0;
    } else if (state != FLASH_LOG_READY) {
        return 0;
    }
    const uint32_t cap = capacity();
    return used + pending < cap ? cap - used - pending : 0u;
}

// ---- Flash ----------------------------------------------------------------------------------------------------------

static bool page_erased(uint32_t offset) {
    const uint32_t *w = (const uint32_t *)(flash_log_port_base() + offset);
    for (uint32_t i = 0; i < FLASH_LOG_PAGE / 4u; i++) {
        if (w[i] != UINT32_MAX) {
            return false;
        }
    }
    return true;
}

static bool start_valid(void) {
    const uint8_t *s = flash_log_port_base();
    return get32(s) == START_MAGIC && get16(s + 4) == FORMAT && get32(s + 8) == capacity();
}

// The saved position still matches flash: the last saved word is written and the next one is erased. If another build
// appended to the log, or cleared it, since this RAM state was written, it doesn't.
static bool position_matches(void) {
    const uint8_t *s = flash_log_port_base() + START_BYTES;
    const uint32_t saved = m_store.saved;
    if (saved > capacity()) {
        return false;
    }
    if (saved >= 4u && get32(s + saved - 4u) == UINT32_MAX) {
        return false;
    }
    return saved + 4u > capacity() || get32(s + saved) == UINT32_MAX;
}

static void fail(void) {
    if (++m_fails >= MAX_FAILS) {
        m_store.state = FLASH_LOG_BROKEN;
    }
}

// Applies the result of the operation that completed.
static void op_finish(void) {
    const uint8_t op = m_op;
    m_op = OP_NONE;
    m_op_done = false;
    if (m_op_gen != m_gen) {
        return;
    }
    if (!m_op_ok) {
        fail();
        return;
    }
    if (op == OP_WRITE) {
        const uint8_t *dst = flash_log_port_base() + START_BYTES + m_store.saved;
        if (memcmp(dst, m_wbuf, m_op_len) != 0) {
            m_store.state = FLASH_LOG_BROKEN;
            return;
        }
        m_fails = 0;
        LOCK();
        m_store.saved += m_op_len;
        UNLOCK();
    } else if (op == OP_START) {
        m_fails = 0;
        m_store.state = start_valid() ? FLASH_LOG_READY : FLASH_LOG_BROKEN;
    } else if (op == OP_ERASE) {
        m_fails = 0;  // the next step checks the page again
    }
}

static bool op_start(uint8_t op, uint32_t offset, uint32_t len) {
    m_op_done = false;
    m_op = op;
    m_op_len = len;
    m_op_gen = m_gen;
    const bool started =
        op == OP_ERASE ? flash_log_port_erase_page(offset) : flash_log_port_write(offset, m_wbuf, len);
    if (!started) {
        m_op = OP_NONE;
    }
    return started;
}

// Checks the pages from erase_next, erases the first that holds data, and writes the start block once all are erased.
static void erase_step(void) {
    while (m_store.erase_next < flash_log_port_size()) {
        if (!page_erased(m_store.erase_next)) {
            op_start(OP_ERASE, m_store.erase_next, 0);
            return;
        }
        m_store.erase_next += FLASH_LOG_PAGE;
    }
    memset(m_wbuf, 0, START_BYTES);
    uint8_t *b = (uint8_t *)m_wbuf;
    put32(b, START_MAGIC);
    put16(b + 4, FORMAT);
    put32(b + 8, capacity());
    op_start(OP_START, 0, START_BYTES);
}

// Writes the next piece of the RAM buffer. Returns whether a write started.
static bool save_step(uint32_t piece) {
    uint32_t saved, pending;
    LOCK();
    saved = m_store.saved;
    pending = m_store.head - saved;
    UNLOCK();
    if (pending == 0) {
        return false;
    }
    uint32_t n = pending < piece ? pending : piece;
    if (n > capacity() - saved) {
        n = capacity() - saved;
    }
    if (n == 0) {
        m_store.state = FLASH_LOG_FULL;
        return false;
    }
    uint8_t *b = (uint8_t *)m_wbuf;
    LOCK();
    for (uint32_t i = 0; i < n; i++) {
        b[i] = m_store.ram[(saved + i) % FLASH_LOG_RAM_BYTES];
    }
    UNLOCK();
    return op_start(OP_WRITE, START_BYTES + saved, n);
}

void flash_log_port_done(bool ok) {
    m_op_ok = ok;
    m_op_done = true;
}

bool flash_log_busy(void) {
    return flash_log_port_busy();
}

void flash_log_wait(void) {
    flash_log_port_wait();
}

void flash_log_process(bool quiet) {
    if (!store_valid()) {
        return;
    }
    if (m_op != OP_NONE) {
        if (!m_op_done) {
            return;
        }
        op_finish();
    }
    if (!quiet || flash_log_port_busy()) {
        return;
    }
    if (m_store.state == FLASH_LOG_ERASING) {
        erase_step();
    } else if (m_store.state == FLASH_LOG_READY) {
        save_step(PIECE_QUIET);
    }
}

// Waits for the operation in progress, if any, and applies its result. Returns false if it never completed.
static bool op_wait(void) {
    for (uint32_t i = 0; m_op != OP_NONE && !m_op_done && i < 100000u; i++) {
        flash_log_port_wait();
    }
    if (m_op != OP_NONE && m_op_done) {
        op_finish();
    }
    return m_op == OP_NONE;
}

void flash_log_save_all(void) {
    if (!store_valid() || !op_wait() || m_store.state != FLASH_LOG_READY) {
        return;
    }
    for (uint32_t guard = 0; guard < 4u * FLASH_LOG_RAM_BYTES / PIECE_SLEEP; guard++) {
        if (!save_step(PIECE_SLEEP) || !op_wait() || m_store.state != FLASH_LOG_READY) {
            break;
        }
        WDT_FEED();
    }
}

// ---- Start-up, clear and read-out -----------------------------------------------------------------------------------

// Takes the write position from flash, after the retained RAM lost it, and hands each good entry to the caller, which
// takes its counters from them.
static void recover(flash_log_entry_fn fn) {
    const uint8_t *s = flash_log_port_base() + START_BYTES;
    uint32_t end = capacity();
    while (end >= 4u && get32(s + end - 4u) == UINT32_MAX) {
        end -= 4u;
    }
    uint32_t pos = 0;
    bool bad_run = false;
    while (pos < end) {
        const uint8_t *e = s + pos;
        const uint32_t n = 4u * e[2];
        const bool ok = pos + 8u <= end && e[0] == ENTRY_MAGIC && e[2] >= 2u && pos + n <= end &&
                        e[n - 2u] == e[2] && get16(e + n - 4u) == crc16(e, n - 4u);
        if (!ok) {
            if (!bad_run) {
                m_store.recover_bad++;
            }
            bad_run = true;
            pos += 4u;
            continue;
        }
        bad_run = false;
        if (fn) {
            fn(e[1], e + 4, n - 8u);
        }
        pos += n;
    }
    m_store.saved = end;
    m_store.head = end;
    m_store.flags |= FLASH_LOG_RECOVERED;
    m_store.state = FLASH_LOG_READY;
}

bool flash_log_init(flash_log_entry_fn fn) {
    const bool flash = flash_log_port_base() != NULL;  // also sets up the port, which every boot needs before a write
    if (store_valid()) {
        if (m_store.state == FLASH_LOG_ERASING) {
            m_store.erase_next = 0;  // check every page again: another build may have written meanwhile
            return false;
        }
        const bool saving = m_store.state == FLASH_LOG_READY || m_store.state == FLASH_LOG_FULL;
        if (!flash || !saving || (start_valid() && position_matches())) {
            return false;
        }
    }
    store_reset();
    if (flash && start_valid()) {
        recover(fn);
    }
    append_firmware();
    return true;
}

void flash_log_clear(void) {
    LOCK();
    store_reset();
    m_fails = 0;
    m_gen++;
    UNLOCK();
    append_firmware();
}

void flash_log_info(flash_log_info_t *out) {
    memset(out, 0, sizeof(*out));
    LOCK();
    if (!store_valid()) {
        store_reset();
    }
    out->format = FORMAT;
    out->state = m_store.state;
    out->flags = m_store.flags;
    out->erase_left = m_store.state == FLASH_LOG_ERASING
                          ? (uint16_t)((flash_log_port_size() - m_store.erase_next) / FLASH_LOG_PAGE)
                          : 0u;
    out->recover_bad = m_store.recover_bad;
    out->capacity = flash_log_port_base() ? capacity() : 0u;
    out->saved = m_store.saved;
    out->pending = m_store.head - m_store.saved;
    out->ram_size = FLASH_LOG_RAM_BYTES;
    out->dropped = m_store.dropped;
    UNLOCK();
}

size_t flash_log_read(uint32_t offset, uint8_t *out, size_t max, uint32_t *end_out) {
    size_t n = 0;
    uint32_t end = 0;
    if (!store_valid()) {
        *end_out = 0;
        return 0;
    }
    while (n < max) {
        const uint32_t pos = offset + (uint32_t)n;
        uint32_t saved;
        size_t take = 0;
        LOCK();
        saved = m_store.saved;
        end = m_store.head;
        if (pos >= saved && pos < end) {
            // At most 256 bytes with interrupts off.
            take = end - pos < max - n ? end - pos : max - n;
            take = take < 256u ? take : 256u;
            for (size_t i = 0; i < take; i++) {
                out[n + i] = m_store.ram[(pos + i) % FLASH_LOG_RAM_BYTES];
            }
        }
        UNLOCK();
        if (pos < saved) {
            take = saved - pos < max - n ? saved - pos : max - n;
            memcpy(out + n, flash_log_port_base() + START_BYTES + pos, take);
        }
        if (take == 0) {
            break;
        }
        n += take;
    }
    *end_out = end;
    return n;
}

void flash_log_retained(const void **at, size_t *size) {
    *at = &m_store;
    *size = sizeof(m_store);
}
