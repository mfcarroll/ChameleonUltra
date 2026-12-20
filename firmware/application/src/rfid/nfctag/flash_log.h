#ifndef FLASH_LOG_H
#define FLASH_LOG_H

// EXPERIMENT exp/field-measure: a test log in flash that survives sleep, a flash, a power-on reset and a flat battery.
//
// The log is one stream of entries in the flash area at 0x97000-0xC7000. It uses the same start block and entry
// framing as the daily's interactive LF log (lf_ia_trace.c, LF_IA_LOG_FORMAT 1), so a build that writes either log
// keeps the other's entries, and every reader steps over entry types it doesn't know. A test that needs a log of its
// own adds entry types (16 and up for the field measurement) and calls flash_log_append().
//
// Entries go to a RAM buffer first, in the retained noinit RAM. flash_log_process() saves the buffer to flash in small
// pieces, only while its caller says nothing is timing-critical (writing flash halts the CPU: about 41 us a word, 85 ms
// a page erase). flash_log_save_all() saves the rest before sleep, an update, or the low-battery shutdown.

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifndef FLASH_LOG_RAM_BYTES
#define FLASH_LOG_RAM_BYTES (8192u)
#endif

// Entry types shared with lf_ia_trace.c. E_FIRMWARE's payload is the firmware's git version, NUL-padded.
#define FLASH_LOG_E_FIRMWARE (5u)

typedef enum {
    FLASH_LOG_ERASING = 1,  // checking and erasing the flash area, page by page
    FLASH_LOG_READY = 2,    // saving
    FLASH_LOG_FULL = 3,     // the flash area has no room for the next piece
    FLASH_LOG_BROKEN = 4,   // the flash area overlaps other data, or writes keep failing: the log saves nothing
} flash_log_state_t;

#define FLASH_LOG_RECOVERED (1u << 0)  // at the last start-up that lost the retained RAM, the position came from flash

// The read-out's summary, as sent over USB (little-endian).
typedef struct __attribute__((packed)) {
    uint8_t format;        // the entries' layout (1, as lf_ia_trace.c)
    uint8_t state;         // flash_log_state_t
    uint8_t flags;         // FLASH_LOG_RECOVERED
    uint8_t reserved;
    uint16_t erase_left;   // pages still to check or erase
    uint16_t recover_bad;  // entries with a bad checksum found at the last recovery from flash
    uint32_t capacity;     // stream bytes the flash area holds
    uint32_t saved;        // stream bytes in flash
    uint32_t pending;      // stream bytes in RAM, after the saved ones
    uint32_t ram_size;     // the RAM buffer's size
    uint32_t dropped;      // entries lost because the RAM buffer was full
} flash_log_info_t;

// Called for each entry with a good checksum, in order, when start-up recovers the log from flash.
typedef void (*flash_log_entry_fn)(uint8_t type, const uint8_t *payload, uint32_t len);

// Once at start-up, after the SoftDevice. If the retained RAM lost the log's state (a power-on reset, a flash, or
// another build's entries written since), takes the write position from flash, passes each entry to recover, and
// logs an E_FIRMWARE entry. Returns whether it did.
bool flash_log_init(flash_log_entry_fn recover);

// Appends one entry to the RAM buffer. Returns false, and counts it as dropped, if the buffer has no room. Safe in
// interrupt context.
bool flash_log_append(uint8_t type, const void *payload, uint32_t len);

// The stream bytes the flash area can still take after what the RAM buffer holds. 0 if the log can't save.
uint32_t flash_log_room(void);

// From the main loop. If quiet, erases or saves one small piece when there is work to do.
void flash_log_process(bool quiet);
// A flash operation is in progress. flash_log_wait() waits for it to finish.
bool flash_log_busy(void);
void flash_log_wait(void);
// Saves everything in RAM, waiting for each write. Does nothing while the log is erasing.
void flash_log_save_all(void);

// Restarts the log: empties the RAM buffer and erases the flash area page by page while quiet, the other log's
// entries too. Saves nothing until the erase has finished. Entries appended meanwhile wait in RAM.
void flash_log_clear(void);

void flash_log_info(flash_log_info_t *out);
// Copies up to max stream bytes from offset into out. Returns how many. end_out receives the stream's end (saved plus
// pending). A byte keeps its offset and value when it moves from RAM to flash, so a read in several pieces gives one
// stream, unless a clear comes between them.
size_t flash_log_read(uint32_t offset, uint8_t *out, size_t max, uint32_t *end_out);

// The retained RAM the log keeps its state in, for a noinit wipe that has to leave it alone.
void flash_log_retained(const void **at, size_t *size);

#endif
