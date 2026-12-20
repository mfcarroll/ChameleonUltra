#ifndef FLASH_LOG_PORT_H
#define FLASH_LOG_PORT_H

// The log's flash area, as flash_log.c uses it: memory-mapped reads, and one asynchronous write or page erase at a
// time. flash_log_port.c implements it with nrf_fstorage and the SoftDevice. The host tests implement it with an
// array.

#include <stdbool.h>
#include <stdint.h>

#define FLASH_LOG_PAGE (4096u)

// The area, or NULL if the log may not use it (it overlaps FDS).
const uint8_t *flash_log_port_base(void);
uint32_t flash_log_port_size(void);

// Start one operation. src stays valid until it completes. len and offset are multiples of 4. Return false if the
// operation could not start, for example while another one runs.
bool flash_log_port_write(uint32_t offset, const void *src, uint32_t len);
bool flash_log_port_erase_page(uint32_t offset);
bool flash_log_port_busy(void);
void flash_log_port_wait(void);

// The port calls this when an operation completes, from its event context.
void flash_log_port_done(bool ok);

#endif
